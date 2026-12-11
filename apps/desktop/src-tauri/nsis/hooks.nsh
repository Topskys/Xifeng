; Xifeng 安装器钩子（Tauri NSIS）
;
; 默认落点：优先 `D:\Program Files (x86)\Xifeng`（该目录存在时），
; 否则回退 `%LOCALAPPDATA%\Programs\Xifeng`。
; 为什么不让默认落 `%LOCALAPPDATA%\Xifeng`：那是用户数据目录（D21），
; exe/core 与 db/models 混在一起，用户删安装目录重装就会顺手删掉历史。
; 只改**默认值**：用户在目录页手选了别的路径则原样尊重。

!macro NSIS_HOOK_PREINSTALL
  ${If} $INSTDIR == "$LOCALAPPDATA\Xifeng"
    ${If} ${FileExists} "D:\Program Files (x86)\*.*"
      StrCpy $INSTDIR "D:\Program Files (x86)\Xifeng"
    ${Else}
      StrCpy $INSTDIR "$LOCALAPPDATA\Programs\Xifeng"
    ${EndIf}
    SetOutPath "$INSTDIR"
  ${EndIf}
!macroend

; v2：根目录 python311.dll 只需在加载期被找到，不另存一份字节。
; 用硬链接指向 python\python311.dll；失败则退回复制（Tauri resources 已放一份）。
; 根目录不再需要 Lib/ 与 DLLs/：PYTHONHOME 指向 python\，pyo3 已关闭 auto-initialize。
!macro NSIS_HOOK_POSTINSTALL
  SetOutPath "$INSTDIR"
  ; python311.dll 用硬链接（零字节重复）；其余 DLL 直接复制到根目录供加载器解析。
  Delete "$INSTDIR\python311.dll"
  System::Call 'kernel32::CreateHardLinkW(w "$INSTDIR\python311.dll", w "$INSTDIR\python\python311.dll", p 0) .r0'
  ${If} $0 == 0
    CopyFiles /SILENT "$INSTDIR\python\python311.dll" "$INSTDIR\python311.dll"
  ${EndIf}
  CopyFiles /SILENT "$INSTDIR\python\python3.dll" "$INSTDIR\python3.dll"
  CopyFiles /SILENT "$INSTDIR\python\vcruntime140.dll" "$INSTDIR\vcruntime140.dll"
  CopyFiles /SILENT "$INSTDIR\python\vcruntime140_1.dll" "$INSTDIR\vcruntime140_1.dll"
!macroend
