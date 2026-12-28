<#
.SYNOPSIS
Lint PowerShell functions for assignments that overwrite a parameter through another spelling. Reads only.

.DESCRIPTION
PowerShell variable names ignore case, so inside function F([string]$Original) the assignment $original = ...
overwrites the parameter $Original. In every function and class method the lint lists each assignment to a variable
whose name equals one of that function's parameters ignoring case but differs in case: $x = and its compound forms,
[type]$x =, each element of $a, $b =, a foreach loop variable, and ++ or --. Reading a parameter through another
spelling reads the parameter itself and is not listed. A nested function is checked against its own parameters.
Not checked: script-level param() blocks, scope-qualified variables such as $local:x, and Set-Variable; an
assignment inside a child scope such as & { } is listed like any other.

Errors: parse-error, case-variant-assignment.
Without -Path it checks every tracked *.ps1 and *.psm1 file of this repository.
Prints one JSON report and writes nothing; exit 0 when there is no finding, 1 otherwise.

.EXAMPLE
pwsh -NoProfile -File D:/agents/projects/统一环境/scripts/Invoke-PowerShellParameterCaseLint.ps1

.EXAMPLE
& D:/agents/projects/统一环境/scripts/Invoke-PowerShellParameterCaseLint.ps1 -Path .\a.ps1, .\b.ps1
Checks only the named files. Name several files in-process like this: pwsh -File passes them as one string.
#>
[CmdletBinding()]
param(
    [string[]]$Path
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$utf8 = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$projectRoot = Split-Path -Parent $PSScriptRoot

function New-Finding([string]$Code, [string]$File, [int]$Line, [string]$Detail) {
    [ordered]@{ code = $Code; path = $File; line = $Line; detail = $Detail }
}

# No top-level PS AST helpers needed; CodexLint.ParameterCaseScanner performs single-pass AstVisitor2 traversal in C#.

$files = @(if ($Path) {
    foreach ($file in $Path) { [pscustomobject]@{ name = $file; fullPath = (Resolve-Path -LiteralPath $file).ProviderPath } }
} else {
    $tracked = @(git -C $projectRoot -c core.quotepath=false ls-files -- '*.ps1' '*.psm1')
    if ($LASTEXITCODE -ne 0) { throw "git ls-files failed in $projectRoot" }
    # A tracked file deleted in the work tree has nothing left to check.
    foreach ($file in $tracked) {
        $fullPath = Join-Path $projectRoot $file
        if ([System.IO.File]::Exists($fullPath)) { [pscustomobject]@{ name = $file; fullPath = $fullPath } }
    }
})

if (-not ('CodexLint.ParameterCaseScanner' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Management.Automation.Language;
using System.Threading.Tasks;

namespace CodexLint
{
    public sealed class ParameterCaseFinding
    {
        public string Code;
        public string Path;
        public int Line;
        public string Detail;
    }

    public static class ParameterCaseScanner
    {
        private static void CollectAssignedVariables(Ast node, List<VariableExpressionAst> target)
        {
            if (node is VariableExpressionAst varExpr)
            {
                target.Add(varExpr);
            }
            else if (node is AttributedExpressionAst attrExpr)
            {
                CollectAssignedVariables(attrExpr.Child, target);
            }
            else if (node is ArrayLiteralAst arrLit)
            {
                foreach (var elem in arrLit.Elements) CollectAssignedVariables(elem, target);
            }
        }

        private static Ast GetEnclosingFunction(Ast node)
        {
            var current = node.Parent;
            while (current != null &&
                   !(current is FunctionDefinitionAst) &&
                   !(current is FunctionMemberAst))
            {
                current = current.Parent;
            }
            return current;
        }

        private static List<string> GetFunctionParameters(Ast fn, out string fnName)
        {
            var result = new List<string>();
            if (fn is FunctionDefinitionAst fnDef)
            {
                fnName = fnDef.Name;
                if (fnDef.Parameters != null)
                {
                    foreach (var p in fnDef.Parameters) result.Add(p.Name.VariablePath.UserPath);
                }
                if (fnDef.Body != null && fnDef.Body.ParamBlock != null && fnDef.Body.ParamBlock.Parameters != null)
                {
                    foreach (var p in fnDef.Body.ParamBlock.Parameters) result.Add(p.Name.VariablePath.UserPath);
                }
            }
            else if (fn is FunctionMemberAst fnMem)
            {
                fnName = fnMem.Name;
                if (fnMem.Parameters != null)
                {
                    foreach (var p in fnMem.Parameters) result.Add(p.Name.VariablePath.UserPath);
                }
                if (fnMem.Body != null && fnMem.Body.ParamBlock != null && fnMem.Body.ParamBlock.Parameters != null)
                {
                    foreach (var p in fnMem.Body.ParamBlock.Parameters) result.Add(p.Name.VariablePath.UserPath);
                }
            }
            else
            {
                fnName = string.Empty;
            }
            return result;
        }

        private sealed class RebindVisitor : AstVisitor2
        {
            private readonly string _fileName;
            private readonly List<ParameterCaseFinding> _findings;
            private readonly Dictionary<Ast, Tuple<string, List<string>>> _paramCache = new Dictionary<Ast, Tuple<string, List<string>>>();

            public RebindVisitor(string fileName, List<ParameterCaseFinding> findings)
            {
                _fileName = fileName;
                _findings = findings;
            }

            private void CheckRebind(Ast stmt, Ast targetRoot, VariableExpressionAst singleVar)
            {
                var fn = GetEnclosingFunction(stmt);
                if (fn == null) return;
                Tuple<string, List<string>> info;
                if (!_paramCache.TryGetValue(fn, out info))
                {
                    string fnName;
                    var parms = GetFunctionParameters(fn, out fnName);
                    info = Tuple.Create(fnName, parms);
                    _paramCache[fn] = info;
                }
                if (info.Item2.Count == 0) return;

                var targets = new List<VariableExpressionAst>();
                if (singleVar != null) targets.Add(singleVar);
                else CollectAssignedVariables(targetRoot, targets);

                foreach (var target in targets)
                {
                    string name = target.VariablePath.UserPath;
                    foreach (var parameter in info.Item2)
                    {
                        if (string.Equals(parameter, name, StringComparison.OrdinalIgnoreCase) &&
                            !string.Equals(parameter, name, StringComparison.Ordinal))
                        {
                            _findings.Add(new ParameterCaseFinding
                            {
                                Code = "case-variant-assignment",
                                Path = _fileName,
                                Line = target.Extent.StartLineNumber,
                                Detail = string.Format("{0} assigns ${1}, which is the parameter ${2}", info.Item1, name, parameter)
                            });
                        }
                    }
                }
            }

            public override AstVisitAction VisitAssignmentStatement(AssignmentStatementAst stmt)
            {
                CheckRebind(stmt, stmt.Left, null);
                return AstVisitAction.Continue;
            }

            public override AstVisitAction VisitForEachStatement(ForEachStatementAst stmt)
            {
                CheckRebind(stmt, null, stmt.Variable);
                return AstVisitAction.Continue;
            }

            public override AstVisitAction VisitUnaryExpression(UnaryExpressionAst expr)
            {
                if (expr.TokenKind == TokenKind.PlusPlus ||
                    expr.TokenKind == TokenKind.MinusMinus ||
                    expr.TokenKind == TokenKind.PostfixPlusPlus ||
                    expr.TokenKind == TokenKind.PostfixMinusMinus)
                {
                    CheckRebind(expr, expr.Child, null);
                }
                return AstVisitAction.Continue;
            }
        }

        public static List<ParameterCaseFinding> Scan(string[] names, string[] fullPaths)
        {
            int count = names.Length;
            var perFile = new List<ParameterCaseFinding>[count];

            Action<int> process = idx =>
            {
                string name = names[idx];
                string fullPath = fullPaths[idx];
                Token[] tokens;
                ParseError[] parseErrors;
                var ast = Parser.ParseFile(fullPath, out tokens, out parseErrors);
                var list = new List<ParameterCaseFinding>();
                if (parseErrors != null && parseErrors.Length > 0)
                {
                    list.Add(new ParameterCaseFinding
                    {
                        Code = "parse-error",
                        Path = name,
                        Line = parseErrors[0].Extent.StartLineNumber,
                        Detail = parseErrors[0].Message
                    });
                    perFile[idx] = list;
                    return;
                }
                var visitor = new RebindVisitor(name, list);
                ast.Visit(visitor);
                perFile[idx] = list;
            };

            if (count <= 4)
            {
                for (int i = 0; i < count; i++) process(i);
            }
            else
            {
                Parallel.For(0, count, process);
            }

            var all = new List<ParameterCaseFinding>();
            for (int i = 0; i < count; i++)
            {
                if (perFile[i] != null) all.AddRange(perFile[i]);
            }
            return all;
        }
    }
}
'@
}

$names = [string[]]@($files | ForEach-Object { [string]$_.name })
$fullPaths = [string[]]@($files | ForEach-Object { [string]$_.fullPath })
$rawFindings = [CodexLint.ParameterCaseScanner]::Scan($names, $fullPaths)
$findings = [System.Collections.Generic.List[object]]::new($rawFindings.Count)
foreach ($item in $rawFindings) {
    $findings.Add((New-Finding $item.Code $item.Path $item.Line $item.Detail))
}

[ordered]@{
    status   = if ($findings.Count) { 'error' } else { 'ok' }
    files    = $files.Count
    errors   = $findings.Count
    findings = @($findings)
} | ConvertTo-Json -Depth 4 -Compress
exit $(if ($findings.Count) { 1 } else { 0 })
