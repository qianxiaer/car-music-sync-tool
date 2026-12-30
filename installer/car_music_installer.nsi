; 车载音乐管家 NSIS 安装包脚本（Unicode + 静默覆盖升级 + /WAITPID + /LAUNCH）
Unicode True

!ifndef APP_VERSION
  !define APP_VERSION "2.4.0"
!endif
!ifndef PORTABLE_EXE
  !define PORTABLE_EXE "..\dist\车载音乐管家.exe"
!endif
!ifndef OUT_FILE
  !define OUT_FILE "..\dist\release\car-music-sync-tool-v${APP_VERSION}-windows-x64-setup.exe"
!endif
!ifndef ICON_FILE
  !define ICON_FILE "..\app_icon.ico"
!endif

!define APP_NAME "车载音乐管家"
!define APP_EXE_NAME "车载音乐管家.exe"
!define APP_REG_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\CarMusicManager"

!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "LogicLib.nsh"

Name "${APP_NAME} v${APP_VERSION}"
OutFile "${OUT_FILE}"
InstallDir "$LOCALAPPDATA\CarMusicManager"
InstallDirRegKey HKCU "${APP_REG_KEY}" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma

VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "${APP_NAME}"
VIAddVersionKey "FileDescription" "${APP_NAME} 安装程序"
VIAddVersionKey "ProductVersion" "${APP_VERSION}"
VIAddVersionKey "FileVersion" "${APP_VERSION}.0"
VIAddVersionKey "LegalCopyright" "Car Music Manager"

!define MUI_ICON "${ICON_FILE}"
!define MUI_UNICON "${ICON_FILE}"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE_NAME}"
!define MUI_FINISHPAGE_RUN_TEXT "立即启动 ${APP_NAME}"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "SimpChinese"

Function .onInit
  ${GetParameters} $R0
  ClearErrors
  ${GetOptions} $R0 "/WAITPID=" $R1
  ${IfNot} ${Errors}
    ${If} $R1 != ""
      ${If} $R1 != "0"
        ; SYNCHRONIZE = 0x00100000, wait up to 15000ms for previous app instance to release file lock
        System::Call 'kernel32::OpenProcess(i 0x00100000, i 0, i $R1) p.r0'
        ${If} $0 P<> 0
          System::Call 'kernel32::WaitForSingleObject(p r0, i 15000) i.r1'
          System::Call 'kernel32::CloseHandle(p r0)'
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
FunctionEnd

Section "MainSection" SecMain
  SetOutPath "$INSTDIR"
  File "/oname=${APP_EXE_NAME}" "${PORTABLE_EXE}"

  ; 写入安装版标识，供自更新模块识别走安装版升级流
  FileOpen $0 "$INSTDIR\.installed" w
  FileWrite $0 "installed=1$\r$\nversion=${APP_VERSION}$\r$\n"
  FileClose $0

  WriteUninstaller "$INSTDIR\Uninstall.exe"

  ; 快捷方式
  CreateDirectory "$SMPROGRAMS\${APP_NAME}"
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE_NAME}"
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\卸载 ${APP_NAME}.lnk" "$INSTDIR\Uninstall.exe"
  CreateShortCut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE_NAME}"

  ; 固定卸载注册表键，覆盖升级不产生重复项
  WriteRegStr HKCU "${APP_REG_KEY}" "DisplayName" "${APP_NAME}"
  WriteRegStr HKCU "${APP_REG_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${APP_REG_KEY}" "Publisher" "qianxiaer"
  WriteRegStr HKCU "${APP_REG_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${APP_REG_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE_NAME}"
  WriteRegStr HKCU "${APP_REG_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${APP_REG_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${APP_REG_KEY}" "NoRepair" 1
SectionEnd

Function .onInstSuccess
  ${GetParameters} $R0
  ClearErrors
  ${GetOptions} $R0 "/LAUNCH" $R1
  ${IfNot} ${Errors}
    Exec '"$INSTDIR\${APP_EXE_NAME}"'
  ${EndIf}
FunctionEnd

Section "Uninstall"
  ; 卸载程序本体与快捷方式，保留用户本地曲库与 %APPDATA%\CarMusicManager 配置
  Delete "$INSTDIR\${APP_EXE_NAME}"
  Delete "$INSTDIR\.installed"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"

  Delete "$DESKTOP\${APP_NAME}.lnk"
  Delete "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk"
  Delete "$SMPROGRAMS\${APP_NAME}\卸载 ${APP_NAME}.lnk"
  RMDir "$SMPROGRAMS\${APP_NAME}"

  DeleteRegKey HKCU "${APP_REG_KEY}"
SectionEnd
