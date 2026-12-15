"""Read the official Impeccable Skill channel and resolve its signed Git commit."""
import argparse
from http.client import HTTPException
from io import BytesIO
import json
import os
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


REPO = 'https://api.github.com/repos/pbakaus/impeccable'
GH = 'D:/Codex/tools/gh/bin/gh.exe' if os.name == 'nt' else '/usr/bin/gh'
SITE = 'https://impeccable.style/api/version'
NPM = 'https://registry.npmjs.org/-/package/impeccable/dist-tags'
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}')
MAX_BYTES = 512 * 1024


class Blocked(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, _):
        print('{"ok":false,"status":"blocked","reason":"invalid-arguments"}')
        raise SystemExit(1)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def load(stream):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise Blocked('duplicate-field')
        return obj

    def invalid(_):
        raise Blocked('invalid-json')

    data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Blocked('response-too-large')
    return json.loads(data.decode('utf-8-sig'), object_pairs_hook=unique, parse_constant=invalid)


def fetch(name, url):
    try:
        if url.startswith(REPO + '/'):
            # Only endpoints constructed from a validated version or SHA reach gh.
            response = subprocess.run(
                [GH, 'api', '--hostname', 'github.com', url.removeprefix('https://api.github.com/')],
                env={**os.environ, 'GH_PROMPT_DISABLED': '1', 'GH_NO_UPDATE_NOTIFIER': '1'},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            if response.returncode:
                raise Blocked(f'{name}-gh-failed')
            return load(BytesIO(response.stdout))
        request = Request(url, headers={'User-Agent': 'daily-update-impeccable/1.0', 'Accept': 'application/json'})
        with build_opener(NoRedirect()).open(request, timeout=12) as response:
            return load(response)
    except HTTPError as error:
        error.close()
        raise Blocked(f'{name}-http-{error.code}') from None
    except (OSError, HTTPException, subprocess.TimeoutExpired):
        raise Blocked(f'{name}-unavailable') from None


def resolve(read, target, kind):
    sha = target['sha']
    if target['type'] != kind or not re.fullmatch('[0-9a-f]{40}', sha) or sha == '0' * 40:
        raise Blocked('unexpected-target')
    url = f'{REPO}/git/{kind}s/{sha}'
    if target['url'] != url:
        raise Blocked('unexpected-source')
    obj = read('tag_object' if kind == 'tag' else 'commit', url)
    if obj['sha'] != sha or obj['url'] != url:
        raise Blocked('object-mismatch')
    if kind == 'commit' or 'verification' in obj:
        signature = obj['verification']
        if signature['verified'] is not True or signature['reason'] != 'valid':
            raise Blocked(f'unverified-{kind}')
    return obj


def reconcile(read, requested):
    site = read('site', SITE)
    npm = read('npm', NPM)
    version, beta = site['skills'], site['beta']
    if not VERSION.fullmatch(version) or not VERSION.fullmatch(beta):
        raise Blocked('invalid-channel-version')
    # A promotion may advance both beta pointers to the newly stable version.
    if version != npm['latest'] or beta != npm['beta'] or npm.get('stable', version) != version:
        raise Blocked('channel-conflict')
    if requested is not None and requested != version:
        raise Blocked('not-stable-version')

    tag = 'skill-v' + version
    release = read('release', REPO + '/releases/tags/' + tag)
    # Promotion changes prerelease and make_latest, leaving the original title intact.
    if release['draft'] is not False or release['prerelease'] is not False:
        raise Blocked('not-full-release')
    if release['tag_name'] != tag or release['html_url'] != 'https://github.com/pbakaus/impeccable/releases/tag/' + tag:
        raise Blocked('unexpected-release')
    title = release.get('name')
    if title is not None and not isinstance(title, str):
        raise Blocked('invalid-title')
    ref = read('ref', REPO + '/git/ref/tags/' + tag)
    if ref['ref'] != 'refs/tags/' + tag or ref['url'] != REPO + '/git/refs/tags/' + tag:
        raise Blocked('unexpected-ref')
    target = ref['object']
    if target['type'] == 'tag':
        annotated = resolve(read, target, 'tag')
        if annotated['tag'] != tag:
            raise Blocked('tag-mismatch')
        target = annotated['object']
    commit = resolve(read, target, 'commit')
    return dict(ok=True, status='stable', version=version, beta=beta, tag=tag, commit=commit['sha'],
                repo='pbakaus/impeccable', npm_latest=npm['latest'], draft=False, prerelease=False,
                signature='verified', title_mentions_beta='beta' in (title or '').lower())


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--version', help='Require this exact stable X.Y.Z version')
    parser.add_argument('--fixture', action='store_true', help='Read offline responses as one JSON object on stdin')
    args = parser.parse_args()
    try:
        if args.fixture:
            fixture = load(sys.stdin.buffer)
            result = reconcile(lambda name, url: fixture[name], args.version)
        else:
            result = reconcile(fetch, args.version)
    except Blocked as error:
        result = dict(ok=False, status='blocked', reason=str(error))
    except (KeyError, TypeError, ValueError, RecursionError, OSError):
        result = dict(ok=False, status='blocked', reason='invalid-response')
    result['mode'] = 'fixture' if args.fixture else 'live'
    print(json.dumps(result, separators=(',', ':')))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
