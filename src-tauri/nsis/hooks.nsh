!macro NSIS_HOOK_POSTINSTALL
  ; 写入安装版标记，供自更新模块识别走安装版升级流
  FileOpen $0 "$INSTDIR\.installed" w
  FileWrite $0 "installed=1$\r$\n"
  FileClose $0

  ; 静默更新完成时自动拉起新版主程序
  IfSilent 0 +3
    Sleep 300
    Exec '"$INSTDIR\car-music-sync-tool.exe"'
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  Delete "$INSTDIR\.installed"
!macroend
