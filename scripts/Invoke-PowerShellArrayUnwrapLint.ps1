<#
.SYNOPSIS
Lint PowerShell for $(...) values that lose the array they output. Reads only.

.DESCRIPTION
$(...) collects the output of its statements: an array with one element comes back as that element and an empty
array comes back as $null, so $x = $(if ($a) { $list } else { @('gh') }) leaves $x[0] as 'g'. The lint lists each
assignment $x = $(...) and each hashtable value @{ k = $(...) } whose $(...) outputs an array expression @(...)
or an array literal a, b, either directly or from a branch of if, switch or try/catch/finally or from a loop body
inside it. Write such a value as @(...). Not listed: a target cast to an array type such as [string[]]$x, which
wraps the value again; compound assignments such as +=; ,@(...), which keeps the array; and the bare form
$x = if (...) { @(...) }, whose branches may output scalars on purpose.

Errors: parse-error, subexpression-array-unwrap, double-wrapped-comma-return, byte-array-expression-unwrap, closure-script-function-call.
Without -Path it checks every tracked *.ps1 and *.psm1 file of this repository.
Prints one JSON report and writes nothing; exit 0 when there is no finding, 1 otherwise.

.EXAMPLE
pwsh -NoProfile -File D:/agents/projects/统一环境/scripts/Invoke-PowerShellArrayUnwrapLint.ps1

.EXAMPLE
& D:/agents/projects/统一环境/scripts/Invoke-PowerShellArrayUnwrapLint.ps1 -Path .\a.ps1, .\b.ps1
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

# AST analysis is performed in a single-pass C# AstVisitor2 scanner (CodexLint.ArrayUnwrapScanner).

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

if (-not ('CodexLint.ArrayUnwrapScanner' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Management.Automation.Language;
using System.Text.RegularExpressions;
using System.Threading.Tasks;

namespace CodexLint
{
    public sealed class ArrayUnwrapFinding
    {
        public string Code;
        public string Path;
        public int Line;
        public string Detail;
    }

    internal sealed class ParsedScriptEntry
    {
        public ScriptBlockAst Ast;
        public ParseError[] ParseErrors;
        public HashSet<string> CommaFunctions;
        public HashSet<string> AllFunctions;
    }

    public static class ArrayUnwrapScanner
    {
        private static readonly Regex DotExpandableRegex = new Regex(
            @"^\$PSScriptRoot[\\/](?<rel>[^$'""]+)$",
            RegexOptions.IgnoreCase | RegexOptions.Compiled);

        private static IEnumerable<StatementBlockAst> GetOutputBlocks(Ast statement)
        {
            if (statement is IfStatementAst ifStmt)
            {
                foreach (var clause in ifStmt.Clauses) yield return clause.Item2;
                if (ifStmt.ElseClause != null) yield return ifStmt.ElseClause;
            }
            else if (statement is SwitchStatementAst swStmt)
            {
                foreach (var clause in swStmt.Clauses) yield return clause.Item2;
                if (swStmt.Default != null) yield return swStmt.Default;
            }
            else if (statement is TryStatementAst tryStmt)
            {
                yield return tryStmt.Body;
                foreach (var c in tryStmt.CatchClauses) yield return c.Body;
                if (tryStmt.Finally != null) yield return tryStmt.Finally;
            }
            else if (statement is LoopStatementAst loopStmt)
            {
                yield return loopStmt.Body;
            }
        }

        private static bool OutputsArray(IList<StatementAst> statements)
        {
            if (statements == null) return false;
            foreach (var stmt in statements)
            {
                if (stmt is PipelineAst pipe)
                {
                    if (pipe.PipelineElements.Count != 1) continue;
                    if (!(pipe.PipelineElements[0] is CommandExpressionAst cmdExpr)) continue;
                    var expr = cmdExpr.Expression;
                    if (expr is ArrayExpressionAst ||
                        (expr is ArrayLiteralAst arrLit && arrLit.Elements.Count > 1))
                    {
                        return true;
                    }
                    continue;
                }
                foreach (var block in GetOutputBlocks(stmt))
                {
                    if (block != null && OutputsArray(block.Statements)) return true;
                }
            }
            return false;
        }

        private static SubExpressionAst GetWholeSubExpression(Ast value)
        {
            if (value is PipelineAst pipe && pipe.PipelineElements.Count == 1)
            {
                value = pipe.PipelineElements[0];
            }
            if (value is CommandExpressionAst cmdExpr && cmdExpr.Expression is SubExpressionAst sub)
            {
                return sub;
            }
            return null;
        }

        private static bool UnwrapsArray(Ast value)
        {
            var sub = GetWholeSubExpression(value);
            return sub != null && OutputsArray(sub.SubExpression.Statements);
        }

        private static bool OutputsByteArray(IList<StatementAst> statements)
        {
            if (statements == null) return false;
            foreach (var stmt in statements)
            {
                if (stmt is PipelineAst pipe)
                {
                    if (pipe.PipelineElements.Count != 1) continue;
                    if (!(pipe.PipelineElements[0] is CommandExpressionAst cmdExpr)) continue;
                    var expr = cmdExpr.Expression;
                    if (expr is ConvertExpressionAst conv &&
                        conv.Type.TypeName is ArrayTypeName arrType)
                    {
                        var elemName = arrType.ElementType.Name;
                        if (string.Equals(elemName, "byte", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(elemName, "System.Byte", StringComparison.OrdinalIgnoreCase))
                        {
                            return true;
                        }
                    }
                    if (expr is MemberExpressionAst mem &&
                        mem.Member is StringConstantExpressionAst strConst &&
                        string.Equals(strConst.Value, "bytes", StringComparison.OrdinalIgnoreCase))
                    {
                        return true;
                    }
                    continue;
                }
                foreach (var block in GetOutputBlocks(stmt))
                {
                    if (block != null && OutputsByteArray(block.Statements)) return true;
                }
            }
            return false;
        }

        private static bool UnwrapsByteArray(Ast value)
        {
            var sub = GetWholeSubExpression(value);
            if (sub != null)
            {
                return OutputsByteArray(sub.SubExpression.Statements);
            }
            foreach (var block in GetOutputBlocks(value))
            {
                if (block != null && OutputsByteArray(block.Statements)) return true;
            }
            return false;
        }

        private static bool IsCommaArrayReturn(ReturnStatementAst ret)
        {
            if (ret == null || ret.Pipeline == null) return false;
            if (!(ret.Pipeline is PipelineAst pipe) || pipe.PipelineElements.Count != 1) return false;
            if (!(pipe.PipelineElements[0] is CommandExpressionAst el)) return false;
            var expr = el.Expression;
            if (expr is ArrayLiteralAst arrLit && arrLit.Elements.Count == 1 &&
                arrLit.Extent.Text.TrimStart().StartsWith(",", StringComparison.Ordinal))
            {
                return true;
            }
            return expr is UnaryExpressionAst unary && unary.TokenKind == TokenKind.Comma;
        }

        private sealed class ShallowReturnVisitor : AstVisitor2
        {
            public bool Found;
            private readonly ScriptBlockAst _root;
            public ShallowReturnVisitor(ScriptBlockAst root) { _root = root; }
            public override AstVisitAction VisitScriptBlock(ScriptBlockAst sb)
            {
                return ReferenceEquals(sb, _root) ? AstVisitAction.Continue : AstVisitAction.SkipChildren;
            }
            public override AstVisitAction VisitFunctionDefinition(FunctionDefinitionAst fn)
            {
                return AstVisitAction.SkipChildren;
            }
            public override AstVisitAction VisitReturnStatement(ReturnStatementAst ret)
            {
                if (IsCommaArrayReturn(ret))
                {
                    Found = true;
                    return AstVisitAction.StopVisit;
                }
                return AstVisitAction.Continue;
            }
        }

        private sealed class FileNodeCollector : AstVisitor2
        {
            public readonly List<AssignmentStatementAst> Assignments = new List<AssignmentStatementAst>();
            public readonly List<HashtableAst> Hashtables = new List<HashtableAst>();
            public readonly List<ArrayExpressionAst> ArrayExpressions = new List<ArrayExpressionAst>();
            public readonly List<InvokeMemberExpressionAst> ClosureInvocations = new List<InvokeMemberExpressionAst>();

            public override AstVisitAction VisitAssignmentStatement(AssignmentStatementAst stmt)
            {
                if (stmt.Operator == TokenKind.Equals) Assignments.Add(stmt);
                return AstVisitAction.Continue;
            }
            public override AstVisitAction VisitHashtable(HashtableAst ht)
            {
                Hashtables.Add(ht);
                return AstVisitAction.Continue;
            }
            public override AstVisitAction VisitArrayExpression(ArrayExpressionAst arr)
            {
                ArrayExpressions.Add(arr);
                return AstVisitAction.Continue;
            }
            public override AstVisitAction VisitInvokeMemberExpression(InvokeMemberExpressionAst expr)
            {
                if (expr.Member is StringConstantExpressionAst str &&
                    string.Equals(str.Value, "GetNewClosure", StringComparison.OrdinalIgnoreCase))
                {
                    ClosureInvocations.Add(expr);
                }
                return AstVisitAction.Continue;
            }
        }

        private static ScriptBlockAst UnwrapClosureScriptBlock(ExpressionAst expr)
        {
            while (expr is ParenExpressionAst paren &&
                   paren.Pipeline is PipelineAst pipe &&
                   pipe.PipelineElements.Count == 1 &&
                   pipe.PipelineElements[0] is CommandExpressionAst cmdExpr)
            {
                expr = cmdExpr.Expression;
            }
            return expr is ScriptBlockExpressionAst sbExpr ? sbExpr.ScriptBlock : null;
        }

        private sealed class ClosureCommandCollector : AstVisitor2
        {
            public readonly List<CommandAst> Commands = new List<CommandAst>();
            public readonly HashSet<string> LocalFunctions = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

            public override AstVisitAction VisitFunctionDefinition(FunctionDefinitionAst fn)
            {
                LocalFunctions.Add(fn.Name);
                return AstVisitAction.Continue;
            }
            public override AstVisitAction VisitCommand(CommandAst cmd)
            {
                Commands.Add(cmd);
                return AstVisitAction.Continue;
            }
        }

        private sealed class TopLevelDotCollector : AstVisitor2
        {
            private readonly ScriptBlockAst _root;
            public readonly List<CommandAst> Commands = new List<CommandAst>();
            public TopLevelDotCollector(ScriptBlockAst root) { _root = root; }
            public override AstVisitAction VisitScriptBlock(ScriptBlockAst sb)
            {
                return ReferenceEquals(sb, _root) ? AstVisitAction.Continue : AstVisitAction.SkipChildren;
            }
            public override AstVisitAction VisitFunctionDefinition(FunctionDefinitionAst fn)
            {
                return AstVisitAction.SkipChildren;
            }
            public override AstVisitAction VisitCommand(CommandAst cmd)
            {
                if (cmd.InvocationOperator == TokenKind.Dot && cmd.CommandElements.Count >= 1)
                {
                    Commands.Add(cmd);
                }
                return AstVisitAction.Continue;
            }
        }

        private static HashSet<string> ExtractCommaFunctions(ScriptBlockAst ast, List<FunctionDefinitionAst> fns)
        {
            var set = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var fn in fns)
            {
                var rv = new ShallowReturnVisitor(fn.Body);
                fn.Body.Visit(rv);
                if (rv.Found) set.Add(fn.Name);
            }
            return set;
        }

        private static List<string> GetStaticDotSourcedPaths(ScriptBlockAst ast, string scriptDir)
        {
            var paths = new List<string>();
            var collector = new TopLevelDotCollector(ast);
            ast.Visit(collector);
            foreach (var cmd in collector.Commands)
            {
                var targetAst = cmd.CommandElements[0];
                if (targetAst is ParenExpressionAst paren &&
                    paren.Pipeline is PipelineAst pipe &&
                    pipe.PipelineElements.Count == 1 &&
                    pipe.PipelineElements[0] is CommandAst joinCmd)
                {
                    if (string.Equals(joinCmd.GetCommandName(), "Join-Path", StringComparison.OrdinalIgnoreCase) &&
                        joinCmd.CommandElements.Count >= 3)
                    {
                        var nonParam = new List<CommandElementAst>();
                        for (int i = 1; i < joinCmd.CommandElements.Count; i++)
                        {
                            if (!(joinCmd.CommandElements[i] is CommandParameterAst))
                            {
                                nonParam.Add(joinCmd.CommandElements[i]);
                            }
                        }
                        if (nonParam.Count >= 2 &&
                            nonParam[0] is VariableExpressionAst varExpr &&
                            string.Equals(varExpr.VariablePath.UserPath, "PSScriptRoot", StringComparison.OrdinalIgnoreCase) &&
                            nonParam[1] is StringConstantExpressionAst strConst)
                        {
                            var cand = Path.GetFullPath(Path.Combine(scriptDir, strConst.Value));
                            if (File.Exists(cand)) paths.Add(cand);
                        }
                    }
                }
                else if (targetAst is ExpandableStringExpressionAst expStr)
                {
                    var m = DotExpandableRegex.Match(expStr.Value);
                    if (m.Success)
                    {
                        var cand = Path.GetFullPath(Path.Combine(scriptDir, m.Groups["rel"].Value));
                        if (File.Exists(cand)) paths.Add(cand);
                    }
                }
            }
            return paths;
        }

        private static ParsedScriptEntry GetOrParse(string fullPath, ConcurrentDictionary<string, ParsedScriptEntry> cache)
        {
            return cache.GetOrAdd(fullPath, p =>
            {
                Token[] tokens;
                ParseError[] errors;
                var ast = Parser.ParseFile(p, out tokens, out errors);
                HashSet<string> commaFns = null;
                HashSet<string> allFns = null;
                if (errors == null || errors.Length == 0)
                {
                    var fnList = new List<FunctionDefinitionAst>();
                    var fnCollector = new FunctionOnlyCollector(fnList);
                    ast.Visit(fnCollector);
                    commaFns = ExtractCommaFunctions(ast, fnList);
                    allFns = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                    foreach (var fn in fnList) allFns.Add(fn.Name);
                }
                return new ParsedScriptEntry { Ast = ast, ParseErrors = errors, CommaFunctions = commaFns, AllFunctions = allFns };
            });
        }

        private sealed class FunctionOnlyCollector : AstVisitor2
        {
            private readonly List<FunctionDefinitionAst> _list;
            public FunctionOnlyCollector(List<FunctionDefinitionAst> list) { _list = list; }
            public override AstVisitAction VisitFunctionDefinition(FunctionDefinitionAst fn)
            {
                _list.Add(fn);
                return AstVisitAction.Continue;
            }
        }

        public static List<ArrayUnwrapFinding> Scan(string[] names, string[] fullPaths)
        {
            int count = names.Length;
            var cache = new ConcurrentDictionary<string, ParsedScriptEntry>(StringComparer.OrdinalIgnoreCase);
            var perFile = new List<ArrayUnwrapFinding>[count];

            Action<int> process = idx =>
            {
                string name = names[idx];
                string fullPath = fullPaths[idx];
                var entry = GetOrParse(fullPath, cache);
                var list = new List<ArrayUnwrapFinding>();
                if (entry.ParseErrors != null && entry.ParseErrors.Length > 0)
                {
                    list.Add(new ArrayUnwrapFinding
                    {
                        Code = "parse-error",
                        Path = name,
                        Line = entry.ParseErrors[0].Extent.StartLineNumber,
                        Detail = entry.ParseErrors[0].Message
                    });
                    perFile[idx] = list;
                    return;
                }

                var ast = entry.Ast;
                var collector = new FileNodeCollector();
                ast.Visit(collector);

                foreach (var assignment in collector.Assignments)
                {
                    var target = assignment.Left;
                    if (target is ConvertExpressionAst conv)
                    {
                        var typeName = conv.Type.TypeName;
                        if (typeName.IsArray ||
                            string.Equals(typeName.Name, "array", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(typeName.Name, "System.Array", StringComparison.OrdinalIgnoreCase))
                        {
                            continue;
                        }
                    }
                    if (UnwrapsByteArray(assignment.Right))
                    {
                        list.Add(new ArrayUnwrapFinding
                        {
                            Code = "byte-array-expression-unwrap",
                            Path = name,
                            Line = assignment.Extent.StartLineNumber,
                            Detail = string.Format("{0} = if/switch/try/... unrolls byte[] element-by-element; assign in a statement block or prefix with unary comma ,", target.Extent.Text)
                        });
                        continue;
                    }
                    if (UnwrapsArray(assignment.Right))
                    {
                        list.Add(new ArrayUnwrapFinding
                        {
                            Code = "subexpression-array-unwrap",
                            Path = name,
                            Line = assignment.Extent.StartLineNumber,
                            Detail = string.Format("{0} = $(...) unwraps the array it outputs; use @(...)", target.Extent.Text)
                        });
                    }
                }

                foreach (var ht in collector.Hashtables)
                {
                    foreach (var pair in ht.KeyValuePairs)
                    {
                        if (UnwrapsByteArray(pair.Item2))
                        {
                            list.Add(new ArrayUnwrapFinding
                            {
                                Code = "byte-array-expression-unwrap",
                                Path = name,
                                Line = pair.Item2.Extent.StartLineNumber,
                                Detail = string.Format("{0} = if/switch/try/... unrolls byte[] element-by-element; compute before the hashtable or prefix with unary comma ,", pair.Item1.Extent.Text)
                            });
                            continue;
                        }
                        if (UnwrapsArray(pair.Item2))
                        {
                            list.Add(new ArrayUnwrapFinding
                            {
                                Code = "subexpression-array-unwrap",
                                Path = name,
                                Line = pair.Item2.Extent.StartLineNumber,
                                Detail = string.Format("{0} = $(...) unwraps the array it outputs; use @(...)", pair.Item1.Extent.Text)
                            });
                        }
                    }
                }

                var commaFns = new HashSet<string>(entry.CommaFunctions ?? new HashSet<string>(StringComparer.OrdinalIgnoreCase), StringComparer.OrdinalIgnoreCase);
                var scriptFns = new HashSet<string>(entry.AllFunctions ?? new HashSet<string>(StringComparer.OrdinalIgnoreCase), StringComparer.OrdinalIgnoreCase);
                string scriptDir = Path.GetDirectoryName(fullPath);
                foreach (var dotPath in GetStaticDotSourcedPaths(ast, scriptDir))
                {
                    var dotEntry = GetOrParse(dotPath, cache);
                    if (dotEntry.ParseErrors == null || dotEntry.ParseErrors.Length == 0)
                    {
                        if (dotEntry.CommaFunctions != null)
                        {
                            foreach (var fnName in dotEntry.CommaFunctions) commaFns.Add(fnName);
                        }
                        if (dotEntry.AllFunctions != null)
                        {
                            foreach (var fnName in dotEntry.AllFunctions) scriptFns.Add(fnName);
                        }
                    }
                }

                if (scriptFns.Count > 0 && collector.ClosureInvocations.Count > 0)
                {
                    foreach (var inv in collector.ClosureInvocations)
                    {
                        var sbAst = UnwrapClosureScriptBlock(inv.Expression);
                        if (sbAst == null) continue;
                        var closureCollector = new ClosureCommandCollector();
                        sbAst.Visit(closureCollector);
                        foreach (var cmd in closureCollector.Commands)
                        {
                            var calledName = cmd.GetCommandName();
                            if (!string.IsNullOrEmpty(calledName) &&
                                scriptFns.Contains(calledName) &&
                                !closureCollector.LocalFunctions.Contains(calledName))
                            {
                                list.Add(new ArrayUnwrapFinding
                                {
                                    Code = "closure-script-function-call",
                                    Path = name,
                                    Line = cmd.Extent.StartLineNumber,
                                    Detail = string.Format("{0} is defined in script scope and disappears inside .GetNewClosure() under a child scope; pass data explicitly to a plain scriptblock instead", calledName)
                                });
                            }
                        }
                    }
                }

                if (commaFns.Count > 0)
                {
                    foreach (var arrExpr in collector.ArrayExpressions)
                    {
                        var stmts = arrExpr.SubExpression.Statements;
                        if (stmts.Count != 1 || !(stmts[0] is PipelineAst pipe)) continue;
                        if (pipe.PipelineElements.Count != 1 || !(pipe.PipelineElements[0] is CommandAst cmd)) continue;
                        var calledName = cmd.GetCommandName();
                        if (!string.IsNullOrEmpty(calledName) && commaFns.Contains(calledName))
                        {
                            list.Add(new ArrayUnwrapFinding
                            {
                                Code = "double-wrapped-comma-return",
                                Path = name,
                                Line = arrExpr.Extent.StartLineNumber,
                                Detail = string.Format("@({0} ...) wraps a function that already returns ,$array into a 1-element nested array; call {0} without @(...)", calledName)
                            });
                        }
                    }
                }

                // Stable sort by Line matching PowerShell Sort-Object line.
                var indexed = new List<Tuple<int, int, ArrayUnwrapFinding>>(list.Count);
                for (int i = 0; i < list.Count; i++) indexed.Add(Tuple.Create(list[i].Line, i, list[i]));
                indexed.Sort((a, b) => a.Item1 != b.Item1 ? a.Item1.CompareTo(b.Item1) : a.Item2.CompareTo(b.Item2));
                var sorted = new List<ArrayUnwrapFinding>(list.Count);
                foreach (var item in indexed) sorted.Add(item.Item3);
                perFile[idx] = sorted;
            };

            if (count <= 4)
            {
                for (int i = 0; i < count; i++) process(i);
            }
            else
            {
                Parallel.For(0, count, process);
            }

            var all = new List<ArrayUnwrapFinding>();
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
$rawFindings = [CodexLint.ArrayUnwrapScanner]::Scan($names, $fullPaths)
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
