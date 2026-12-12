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
  ${EndIf}
  ; 覆盖安装：NSIS 默认会覆盖同名文件；不删除目录，避免误删用户手动放入的文件
  ; 旧文件若被新版移除，安装包里自然没有，留着也无害；用户数据在 %LOCALAPPDATA%\Xifeng
  SetOutPath "$INSTDIR"
!macroend

; v2：根目录 python311.dll 只需在加载期被找到，不另存一份字节。
; 用硬链接指向 python\python311.dll；失败则退回复制（Tauri resources 已放一份）。
; 根目录不再需要 Lib/ 与 DLLs/：PYTHONHOME 指向 python\，pyo3 已关闭 auto-initialize。
!macro NSIS_HOOK_POSTINSTALL
  SetOutPath "$INSTDIR"
  ; 根目录这些名字必须存在：python311.dll 及其依赖 vcruntime140*.dll 都是 PE **加载期**
  ; 解析的，那时 PATH / SetDllDirectoryW / add_dll_directory 都还没生效，只能靠 exe 目录命中。
  ; 但全部用硬链接指向 python\ 下的原件——同一份字节的第二个名字，不产生重复副本。
  ; 建硬链接失败（文件系统不支持/跨卷）才退回复制。
  Delete "$INSTDIR\python3.dll"   ; 旧版遗留：稳定 ABI 转发器无人 import，清掉
  Delete "$INSTDIR\python311.dll"
  Delete "$INSTDIR\vcruntime140.dll"
  Delete "$INSTDIR\vcruntime140_1.dll"
  System::Call 'kernel32::CreateHardLinkW(w "$INSTDIR\python311.dll", w "$INSTDIR\python\python311.dll", p 0) .r0'
  ${If} $0 == 0
    CopyFiles /SILENT "$INSTDIR\python\python311.dll" "$INSTDIR\python311.dll"
  ${EndIf}
  System::Call 'kernel32::CreateHardLinkW(w "$INSTDIR\vcruntime140.dll", w "$INSTDIR\python\vcruntime140.dll", p 0) .r1'
  ${If} $1 == 0
    CopyFiles /SILENT "$INSTDIR\python\vcruntime140.dll" "$INSTDIR\vcruntime140.dll"
  ${EndIf}
  System::Call 'kernel32::CreateHardLinkW(w "$INSTDIR\vcruntime140_1.dll", w "$INSTDIR\python\vcruntime140_1.dll", p 0) .r2'
  ${If} $2 == 0
    CopyFiles /SILENT "$INSTDIR\python\vcruntime140_1.dll" "$INSTDIR\vcruntime140_1.dll"
  ${EndIf}
!macroend
