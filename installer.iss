; ────────────────────────────────────────────────────────────────────
;  Clicky for Windows — Inno Setup script
;
;  Builds a single Setup-Clicky.exe from the PyInstaller dist folder.
;
;  Prerequisites:
;    1. Run  build.bat  first (produces dist\Clicky\)
;    2. Install Inno Setup 6 from https://jrsoftware.org/isdl.php
;    3. Run:  iscc installer.iss
;
;  Output:  dist\Setup-Clicky.exe   (single-file installer, ~200-400 MB)
; ────────────────────────────────────────────────────────────────────

#define MyAppName        "Clicky"
#define MyAppVersion     "1.7.3"
#ifndef BuildRoot
  #define BuildRoot "dist\Clicky"
#endif
#define MyAppPublisher   "Shashank Singh"
#define MyAppURL         "https://github.com/Bitshank-2338/clicky-windows"
#define MyAppExeName     "Clicky.exe"

[Setup]
AppId={{9A4E3F2C-7B1D-4A8F-9C6E-3D7F1B5E9A0C}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
VersionInfoVersion={#MyAppVersion}.0
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
LicenseFile=LICENSE
OutputDir=dist
OutputBaseFilename=Setup-Clicky
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
#if FileExists("assets\icon.ico")
  SetupIconFile=assets\icon.ico
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon";  Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"
Name: "startupicon";  Description: "Launch Clicky when Windows &starts";  GroupDescription: "Additional shortcuts:"; Flags: unchecked
; Only offered when Ollama isn't already on the machine. Previously this task
; was checked by default with no detection at all, so every install spent
; 12-15 minutes re-downloading and re-running OllamaSetup.exe over a perfectly
; good existing installation.
Name: "installollama"; Description: "Also download && install Ollama (free local AI engine, ~700 MB) — needed for the no-API-key mode"; GroupDescription: "Free AI engine:"; Check: not OllamaPresent

[InstallDelete]
; Older previews accidentally bundled a foreign ICU that shadows Windows ICU.
Type: files; Name: "{app}\_internal\icuuc.dll"

[Files]
; Everything PyInstaller produced
Source: "{#BuildRoot}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}";                    Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}";          Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}";              Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userstartup}\{#MyAppName}";              Filename: "{app}\{#MyAppExeName}"; Tasks: startupicon

[Run]
; Optional: download + run the official Ollama installer when the user opts in.
;
; Deliberately split into two steps. The single-command version used
; PowerShell's `Start-Process -Wait`, which waits for the target process AND
; every process it spawned. Ollama's installer leaves `ollama app.exe` and
; `ollama.exe` running permanently, so that wait could never return — Ollama
; installed correctly, then Setup sat at a full progress bar reading
; "Downloading and installing Ollama" until the user killed it.
;
; Step 1: PowerShell is only an HTTP client here. It must not launch anything.
Filename: "powershell.exe"; \
  Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://ollama.com/download/OllamaSetup.exe' -OutFile '{tmp}\OllamaSetup.exe' -UseBasicParsing"""; \
  StatusMsg: "Downloading Ollama (~700 MB — this can take a few minutes)..."; \
  Tasks: installollama; \
  Flags: runhidden waituntilterminated

; Step 2: Inno's own waituntilterminated waits on this process only, so the
; background app Ollama leaves behind cannot wedge Setup. skipifdoesntexist
; means a failed download degrades to "no Ollama" instead of an error dialog —
; the first-run wizard can still install it later.
Filename: "{tmp}\OllamaSetup.exe"; \
  Parameters: "/SILENT /NORESTART"; \
  StatusMsg: "Installing Ollama..."; \
  Tasks: installollama; \
  Flags: waituntilterminated skipifdoesntexist

; Offer to launch Clicky after install
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
var
  OllamaChecked: Boolean;
  OllamaFound: Boolean;

function OllamaPresent: Boolean;
begin
  { Cached — Inno calls Check functions repeatedly while drawing the page. }
  if not OllamaChecked then
  begin
    OllamaFound :=
      FileExists(ExpandConstant('{localappdata}\Programs\Ollama\ollama.exe')) or
      FileExists(ExpandConstant('{commonpf}\Ollama\ollama.exe')) or
      FileExists(ExpandConstant('{commonpf64}\Ollama\ollama.exe'));
    OllamaChecked := True;
  end;
  Result := OllamaFound;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    if OllamaPresent then
      MsgBox(
        'Clicky installed successfully!' #13#13
        'Ollama is already installed on this PC, so nothing was downloaded.' #13
        'Clicky will use it automatically.' #13#13
        'On first launch you''ll get a short intro and can add an API key for' #13
        'Claude, OpenAI or Gemini if you''d rather use a cloud model.',
        mbInformation, MB_OK
      )
    else
      MsgBox(
        'Clicky installed successfully!' #13#13
        'On first launch, Clicky will introduce itself and walk you through' #13
        'setting up a free local AI engine — no API key needed.' #13#13
        'Prefer Claude, OpenAI or Gemini? You can paste a key straight into' #13
        'the setup wizard, or later via Tray icon > Setup & Diagnostics >' #13
        'API Keys.',
        mbInformation, MB_OK
      );
  end;
end;
