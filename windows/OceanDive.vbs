' OceanDive launcher: start the local runtime, then the floating companion.
Option Explicit

Dim fso, sh, root, scriptDir, python, pythonw
Dim logDir, logFile, brainCmd
Dim launchArgsFile, launchArgs, clientArgs
Dim ts

Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
root = fso.GetParentFolderName(scriptDir)
python = root & "\.venv\Scripts\python.exe"
pythonw = root & "\.venv\Scripts\pythonw.exe"

If Not fso.FileExists(python) Then
    MsgBox "OceanDive runtime not found. Run windows\install_windows.bat first.", 16, "OceanDive"
    WScript.Quit 1
End If

' Optional extra client arguments, shipped as windows\launch.args (one line, e.g. "--start-paused").
launchArgs = ""
launchArgsFile = scriptDir & "\launch.args"
If fso.FileExists(launchArgsFile) Then
    Set ts = fso.OpenTextFile(launchArgsFile, 1)
    If Not ts.AtEndOfStream Then launchArgs = Trim(ts.ReadLine())
    ts.Close
    Set ts = Nothing
End If

' Brain console output goes to %LOCALAPPDATA%\MiniSkydive\logs\brain.log so a minimized /
' windowless launch still leaves something diagnosable. cmd /c needs the classic
' ""prog" args > "log" 2>&1" wrapping.
logDir = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\MiniSkydive\logs"
EnsureFolder logDir
logFile = logDir & "\brain.log"

sh.CurrentDirectory = root
brainCmd = "cmd /c """"" & python & """" & " -m skydive_agent.cli serve --config config.toml --target windows --live --port 8790 > """ & logFile & """ 2>&1"""
sh.Run brainCmd, 6, False
WScript.Sleep 3000

clientArgs = "windows\miniskydive_win.py --url ws://127.0.0.1:8790/v1/session"
If Len(launchArgs) > 0 Then clientArgs = clientArgs & " " & launchArgs
sh.Run """" & pythonw & """ " & clientArgs, 1, True

Sub EnsureFolder(path)
    Dim parent
    If fso.FolderExists(path) Then Exit Sub
    parent = fso.GetParentFolderName(path)
    If Len(parent) > 0 Then
        If Not fso.FolderExists(parent) Then EnsureFolder parent
    End If
    If Not fso.FolderExists(path) Then fso.CreateFolder path
End Sub
