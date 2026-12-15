"""Exercise the stable-channel CLI at its JSON and HTTPS boundaries."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/daily-update/impeccable-channel.py'
REPO = 'https://api.github.com/repos/pbakaus/impeccable'
COMMIT = 'df119e726bdb4cb2d3a86a9c45b91eaaaabb5135'
TAG = 'skill-v4.13.16'


def promoted():
    return {
        'site': {'skills': '4.13.16', 'beta': '4.13.17'},
        'npm': {'latest': '4.13.16', 'beta': '4.13.17'},
        'release': {'name': 'Skill 4.13.16 (beta)', 'tag_name': TAG, 'draft': False, 'prerelease': False,
                    'html_url': 'https://github.com/pbakaus/impeccable/releases/tag/' + TAG},
        'ref': {'ref': 'refs/tags/' + TAG, 'url': REPO + '/git/refs/tags/' + TAG,
                'object': {'type': 'commit', 'sha': COMMIT, 'url': REPO + '/git/commits/' + COMMIT}},
        'commit': {'sha': COMMIT, 'url': REPO + '/git/commits/' + COMMIT,
                   'verification': {'verified': True, 'reason': 'valid'}},
    }


class ImpeccableChannelTests(unittest.TestCase):
    def fixture(self, data, *args, code=0):
        result = subprocess.run([sys.executable, '-B', '-I', str(SCRIPT), '--fixture', *args],
                                input=data if isinstance(data, str) else json.dumps(data),
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        self.assertEqual(result.stderr, '')
        self.assertNotIn('private-text', result.stdout)
        output = json.loads(result.stdout)
        if code:
            self.assertIs(output['ok'], False)
            self.assertEqual(output['status'], 'blocked')
            self.assertNotIn('commit', output)
        return output

    def test_promoted_release_can_keep_the_old_beta_title(self):
        result = self.fixture(promoted(), '--version', '4.13.16')
        self.assertIs(result['ok'], True)
        self.assertEqual(result['mode'], 'fixture')
        self.assertEqual(result['status'], 'stable')
        self.assertEqual(result['version'], '4.13.16')
        self.assertEqual(result['tag'], TAG)
        self.assertEqual(result['commit'], COMMIT)
        self.assertTrue(result['title_mentions_beta'])
        self.assertEqual(result['signature'], 'verified')

    def test_reject_beta_and_missing_or_disagreeing_signals(self):
        self.assertEqual(self.fixture(promoted(), '--version', '4.13.17', code=1)['reason'], 'not-stable-version')
        self.fixture({'site': promoted()['site']}, code=1)
        for key, change in [
            ('site', {'skills': '4.13.16-beta.1'}), ('site', {'beta': '4.13.16'}),
            ('npm', {'latest': '4.13.17'}), ('npm', {'beta': '4.13.18'}),
            ('npm', {'stable': '4.13.15'}),
            ('release', {'draft': True}), ('release', {'prerelease': True}),
            ('release', {'prerelease': 0}), ('release', {'tag_name': 'cli-v4.13.16'}),
            ('release', {'html_url': 'https://example.invalid/private-text'}),
            ('ref', {'ref': 'refs/tags/skill-v4.13.17'}), ('commit', {'sha': 'e' * 40}),
            ('commit', {'verification': {'verified': False, 'reason': 'invalid'}}),
        ]:
            with self.subTest(key=key, change=change):
                data = promoted()
                data[key].update(change)
                self.fixture(data, code=1)

    def test_both_beta_pointers_can_equal_stable_after_promotion_but_cannot_override_prerelease(self):
        data = promoted()
        data['site']['beta'] = data['npm']['beta'] = '4.13.16'
        self.assertEqual(self.fixture(data)['commit'], COMMIT)
        data['release']['prerelease'] = True
        self.assertEqual(self.fixture(data, code=1)['reason'], 'not-full-release')

    def test_annotated_tag_must_bind_the_same_name_and_commit(self):
        data = promoted()
        target = {'type': 'tag', 'sha': 'a' * 40, 'url': REPO + '/git/tags/' + 'a' * 40}
        data['tag_object'] = dict(target, tag=TAG, object=data['ref']['object'])
        data['ref']['object'] = target
        self.assertEqual(self.fixture(data)['commit'], COMMIT)
        data['tag_object']['verification'] = {'verified': False, 'reason': 'invalid'}
        self.fixture(data, code=1)
        del data['tag_object']['verification']
        data['tag_object']['tag'] = 'skill-v4.13.17'
        self.fixture(data, code=1)

    def test_ambiguous_or_malformed_input_cannot_promote(self):
        self.fixture('{"site":{},' + json.dumps(promoted())[1:], code=1)
        self.fixture(dict(promoted(), ignored='private-text' * 100000), code=1)
        data = promoted()
        data['release']['name'] = {'private-text': 1}
        self.fixture(data, code=1)

    def live(self, data, *, failure=None):
        responses = {
            'https://impeccable.style/api/version': data['site'],
            'https://registry.npmjs.org/-/package/impeccable/dist-tags': data['npm'],
            REPO + '/releases/tags/' + TAG: data['release'],
            REPO + '/git/ref/tags/' + TAG: data['ref'],
            REPO + '/git/commits/' + COMMIT: data['commit'],
        }

        def reply(request, *, timeout):
            self.assertEqual(request.get_method(), 'GET')
            self.assertLessEqual(timeout, 15)
            self.assertNotIn('github.com', request.full_url)
            return BytesIO(json.dumps(responses.pop(request.full_url)).encode())

        def github(argv, **options):
            self.assertEqual(argv[0], 'D:/Codex/tools/gh/bin/gh.exe' if os.name == 'nt' else '/usr/bin/gh')
            self.assertLessEqual(options['timeout'], 15)
            self.assertEqual(argv[1:4], ['api', '--hostname', 'github.com'])
            self.assertFalse(options.get('shell'))
            self.assertEqual(len(argv), 5)
            if failure:
                raise failure
            payload = responses.pop('https://api.github.com/' + argv[4])
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode())

        output = StringIO()
        with patch('urllib.request.OpenerDirector.open', side_effect=reply), patch('subprocess.run', side_effect=github), \
                patch.object(sys, 'argv', [str(SCRIPT)]), redirect_stdout(output), self.assertRaises(SystemExit) as rc:
            runpy.run_path(str(SCRIPT), run_name='__main__')
        self.assertNotIn('private-text', output.getvalue())
        return rc.exception.code, json.loads(output.getvalue()), responses

    def test_default_cli_reads_only_public_channels_and_pinned_github_objects(self):
        code, result, unused = self.live(promoted())
        self.assertEqual(code, 0, result)
        self.assertEqual(unused, {})
        self.assertEqual(result['mode'], 'live')
        self.assertEqual(result['commit'], COMMIT)

    def test_untrusted_ref_url_never_reaches_a_client(self):
        data = promoted()
        data['ref']['object']['url'] = 'https://example.invalid/private-text'
        code, result, unused = self.live(data)
        self.assertEqual(code, 1)
        self.assertEqual(result['reason'], 'unexpected-source')
        self.assertIn(REPO + '/git/commits/' + COMMIT, unused)

    def test_timeout_and_bad_arguments_do_not_echo_raw_data(self):
        code, result, _ = self.live(promoted(), failure=subprocess.TimeoutExpired('private-text', 15))
        self.assertEqual(code, 1)
        self.assertEqual(result['reason'], 'release-unavailable')
        self.fixture(promoted(), '--unknown=private-text', code=1)


if __name__ == '__main__':
    unittest.main()
