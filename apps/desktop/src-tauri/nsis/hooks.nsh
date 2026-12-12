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
  ; python311.dll 用硬链接（零字节重复），PE 加载期由 exe 同级解析。
  Delete "$INSTDIR\python311.dll"
  System::Call 'kernel32::CreateHardLinkW(w "$INSTDIR\python311.dll", w "$INSTDIR\python\python311.dll", p 0) .r0'
  ${If} $0 == 0
    CopyFiles /SILENT "$INSTDIR\python\python311.dll" "$INSTDIR\python311.dll"
  ${EndIf}
  ; VCRUNTIME140*.dll 必须落在 exe 同级：python311.dll 在**加载期**就依赖它，
  ; 此时任何运行时 PATH / SetDllDirectoryW 都还没生效（那是 main 之后的事），
  ; 只能靠「exe 目录 → System32 → 启动时 PATH」这条顺序命中。干净机器没有
  ; VC++ 运行库时 System32 缺失，复制到根目录才是自包含的保证（G33）。
  CopyFiles /SILENT "$INSTDIR\python\vcruntime140.dll" "$INSTDIR\vcruntime140.dll"
  CopyFiles /SILENT "$INSTDIR\python\vcruntime140_1.dll" "$INSTDIR\vcruntime140_1.dll"
  ; python3.dll（稳定 ABI 转发器）无人 import，留在 python\ 即可，不再复制到根目录。
!macroend
