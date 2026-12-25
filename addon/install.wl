(* install.wl - Install MathematicaMCP for auto-loading *)
(* Run this once: wolframscript -file install.wl *)
(* Safe to re-run: any previous MathematicaMCP section in init.m is replaced, *)
(* so upgrades re-point the loader at THIS package copy (a stale loader line *)
(* pointing at an old uv/pip cache path was the main cause of protocol-skew *)
(* warnings after upgrading the Python package). *)

$MCPPackagePath = DirectoryName[$InputFileName];
If[$MCPPackagePath === "", $MCPPackagePath = Directory[]];

$MCPPackageFile = FileNameJoin[{$MCPPackagePath, "MathematicaMCP.wl"}];
$InitPath = FileNameJoin[{$UserBaseDirectory, "Kernel", "init.m"}];

(* WolframScript 15 on Windows can expose local-code-page bytes as Latin-1
   characters in $InputFileName. Only repair a missing path, never a valid one. *)
If[$OperatingSystem === "Windows" && !FileExistsQ[$MCPPackageFile],
  repaired = Quiet @ Check[FromCharacterCode[ToCharacterCode[$MCPPackageFile], $SystemCharacterEncoding], $Failed];
  If[StringQ[repaired] && FileExistsQ[repaired], $MCPPackageFile = repaired];
];

If[!FileExistsQ[$MCPPackageFile],
  Print["Error: MathematicaMCP.wl not found at: ", $MCPPackageFile];
  Exit[1]
];

initContent = If[FileExistsQ[$InitPath], Import[$InitPath, "Text"], ""];
If[!StringQ[initContent], Print["Cannot read existing init.m: ", $InitPath]; Exit[1]];

$MCPPackageFileNormalized = StringReplace[$MCPPackageFile, "\\" -> "/"];
(* The kernel may read init.m with a local Windows code page. Emit a WL string
   literal using only ASCII; do not load the GUI listener in headless kernels. *)
$MCPPackageLiteral = ToString[$MCPPackageFileNormalized, InputForm, CharacterEncoding -> "ASCII"];
loadCode = StringJoin[
  "\n\n(* MathematicaMCP - Auto-load for LLM control *)\n",
  "If[TrueQ[$Notebooks], Quiet @ Get[", $MCPPackageLiteral,
  "]; MathematicaMCP`StartMCPServer[]];\n"
];

(* Replace only the installer-owned loader, preserving unrelated user code. *)
loaderPattern = RegularExpression[
  "(?m)^\\(\\* MathematicaMCP - Auto-load for LLM control \\*\\)\\r?\\n" <>
  "(?:Quiet @ Get\\[.*?\\];\\r?\\nMathematicaMCP`StartMCPServer\\[\\];|" <>
  "If\\[TrueQ\\[\\$Notebooks\\], Quiet @ Get\\[.*?\\]; MathematicaMCP`StartMCPServer\\[\\]\\];)\\r?\\n?"
];
wasConfigured = StringContainsQ[initContent, loaderPattern];
cleanedContent = StringReplace[initContent, loaderPattern -> ""];
cleanedContent = StringReplace[cleanedContent, RegularExpression["[\\r\\n]+$"] -> ""];

If[!DirectoryQ[DirectoryName[$InitPath]],
  CreateDirectory[DirectoryName[$InitPath]]
];

If[Export[$InitPath, cleanedContent <> loadCode, "Text"] === $Failed, Exit[1]];

If[wasConfigured,
  Print["=== MathematicaMCP Updated ==="];
  Print[""];
  Print["Replaced the existing MathematicaMCP section in: ", $InitPath];
  Print["The loader now points at: ", $MCPPackageFileNormalized];
  ,
  Print["=== MathematicaMCP Installation Complete ==="];
  Print[""];
  Print["Added to: ", $InitPath];
];
Print[""];
Print["The MCP server will now auto-start when Mathematica launches."];
Print[""];
Print["To start manually in a running session:"];
Print["  Get[\"", $MCPPackageFileNormalized, "\"];"];
Print["  StartMCPServer[]"];
Print[""];
Print["To uninstall, remove the MathematicaMCP section from init.m"];
