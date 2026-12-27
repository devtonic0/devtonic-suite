; Payload and version are supplied by build_native.py. No network or elevation.
[Setup]
AppId=devtonic0.DevtonicSuite
AppName=Devtonic Suite
AppVersion={#Version}
AppPublisher=Devtonic
AppPublisherURL=https://github.com/devtonic0/devtonic-suite
DefaultDirName={localappdata}\Programs\Devtonic Suite
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
WizardStyle=modern
DisableWelcomePage=no
DisableDirPage=no
DisableProgramGroupPage=yes
SetupIconFile={#Payload}\suite.ico
UninstallDisplayIcon={app}\suite.ico
Compression=lzma2/fast
SolidCompression=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; Flags: unchecked

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Devtonic Suite"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -B ""{app}\launch.py"""; WorkingDir: "{app}"; IconFilename: "{app}\suite.ico"
Name: "{userdesktop}\Devtonic Suite"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -B ""{app}\launch.py"""; WorkingDir: "{app}"; IconFilename: "{app}\suite.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-I -B ""{app}\launch.py"""; WorkingDir: "{app}"; Description: "Launch Devtonic Suite"; Flags: postinstall nowait skipifsilent
