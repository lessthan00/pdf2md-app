; PDF2MD 安装包（NSIS 3 / MUI2）
; 说明：安装包里只有 GUI 本体（约 10 MB），marker 引擎和模型都不打进来，
; 第一次转换时才按需下载 —— 这是"安装包必须做小"的实现方式。

Unicode true
SetCompressor /SOLID lzma
SetCompressorDictSize 32

!define APP_NAME "PDF2MD"
!define APP_VERSION "2.1.5"
!define APP_EXE "PDF2MD.exe"
!define APP_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\PDF2MD"

Name "${APP_NAME} ${APP_VERSION}"
OutFile "..\dist\PDF2MD-Setup-${APP_VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\PDF2MD"
InstallDirRegKey HKCU "${APP_KEY}" "InstallLocation"
RequestExecutionLevel user
XPStyle on
BrandingText "${APP_NAME} ${APP_VERSION} · PDF → Markdown / HTML"

!include "MUI2.nsh"

!define MUI_ABORTWARNING
!define MUI_ICON "..\pdf2md.ico"
!define MUI_UNICON "..\pdf2md.ico"
!define MUI_WELCOMEPAGE_TITLE "${APP_NAME} 安装向导"
!define MUI_WELCOMEPAGE_TEXT "这个安装包很小：里面只有图形界面。$\r$\n$\r$\n不需要预装 Python、pip、uv 或 marker。第一次使用时程序会自己下载 uv、按需安装 Python 3.12，并在自己的数据目录里装 marker-pdf（约 600 MB，一次就好）；识别模型等到第一次转换再下载。$\r$\n$\r$\n点“下一步”继续。"
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "现在启动 ${APP_NAME}"
!define MUI_FINISHPAGE_SHOWREADME "$INSTDIR\快速上手.txt"
!define MUI_FINISHPAGE_SHOWREADME_TEXT "看看快速上手"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "SimpChinese"

Section "主程序" SecMain
  SetOutPath "$INSTDIR"
  File "..\dist\PDF2MD\${APP_EXE}"
  File "/oname=快速上手.txt" "..\packaging\quickstart.txt"
  ; onedir 版运行时需要的 _internal 目录（必须保持这个层级）
  SetOutPath "$INSTDIR\_internal"
  File /r "..\dist\PDF2MD\_internal\*.*"
  SetOutPath "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  CreateDirectory "$SMPROGRAMS\${APP_NAME}"
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}" "" "$INSTDIR\${APP_EXE}" 0
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\卸载 ${APP_NAME}.lnk" "$INSTDIR\Uninstall.exe"
  CreateShortCut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}" "" "$INSTDIR\${APP_EXE}" 0

  WriteRegStr HKCU "${APP_KEY}" "DisplayName" "${APP_NAME} —— PDF 转 Markdown / HTML"
  WriteRegStr HKCU "${APP_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${APP_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
  WriteRegStr HKCU "${APP_KEY}" "Publisher" "PDF2MD"
  WriteRegStr HKCU "${APP_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${APP_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${APP_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${APP_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${APP_KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  Delete "$INSTDIR\${APP_EXE}"
  Delete "$INSTDIR\快速上手.txt"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir /r "$INSTDIR\_internal"
  RMDir "$INSTDIR"

  Delete "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk"
  Delete "$SMPROGRAMS\${APP_NAME}\卸载 ${APP_NAME}.lnk"
  RMDir "$SMPROGRAMS\${APP_NAME}"
  Delete "$DESKTOP\${APP_NAME}.lnk"

  DeleteRegKey HKCU "${APP_KEY}"

  ; 用户数据默认保留，避免误删；静默卸载一律保留
  IfSilent keep_data
  MessageBox MB_YESNO|MB_ICONQUESTION "是否同时删除程序数据（%LOCALAPPDATA%\PDF2MD）？$\r$\n里面是设置、日志和已下载的转换引擎（约 600 MB，默认装在 engine 子目录；如果你改过引擎目录，需要手动删那个目录）。$\r$\n已下载的 marker 模型缓存在别的目录，不会被删除。" IDNO keep_data
  RMDir /r "$LOCALAPPDATA\PDF2MD"
  keep_data:
SectionEnd
