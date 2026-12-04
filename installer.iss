; Inno Setup script for Accessible Video Editor
[Setup]
AppName=Accessible Video Editor
AppVersion=1.2.0
AppPublisher=Accessible Video Editor
DefaultDirName={autopf}\Accessible Video Editor
DefaultGroupName=Accessible Video Editor
OutputDir=Output
OutputBaseFilename=AccessibleVideoEditor-Setup
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
ChangesAssociations=yes
PrivilegesRequiredOverridesAllowed=dialog

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "assoc"; Description: "Open .avep project files with Accessible Video Editor"; GroupDescription: "File types:"

[Files]
Source: "dist\AccessibleVideoEditor\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\Accessible Video Editor"; Filename: "{app}\AccessibleVideoEditor.exe"
Name: "{group}\Uninstall Accessible Video Editor"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Accessible Video Editor"; Filename: "{app}\AccessibleVideoEditor.exe"; Tasks: desktopicon

[Registry]
Root: HKA; Subkey: "Software\Classes\.avep"; ValueType: string; ValueName: ""; ValueData: "AccessibleVideoEditor.Project"; Flags: uninsdeletevalue; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\AccessibleVideoEditor.Project"; ValueType: string; ValueName: ""; ValueData: "Video editor project"; Flags: uninsdeletekey; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\AccessibleVideoEditor.Project\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\AccessibleVideoEditor.exe"" ""%1"""; Tasks: assoc

[Run]
Filename: "{app}\AccessibleVideoEditor.exe"; Description: "Start Accessible Video Editor"; Flags: nowait postinstall skipifsilent
