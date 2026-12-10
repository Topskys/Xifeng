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

; 单进程 PyO3 链接的是 python311.dll（非 abi3，运行时挑不得版本）。
; Windows 的 DLL 搜索不含 core\py，必须在 exe 同级放一份，否则 xifeng.exe 直接启动失败。
; Tauri 的 resources 映射会把这些 DLL 留在 core\py 里（去重），所以这里显式复制。
!macro NSIS_HOOK_POSTINSTALL
  SetOutPath "$INSTDIR"
  CopyFiles /SILENT "$INSTDIR\core\py\python311.dll" "$INSTDIR\python311.dll"
  CopyFiles /SILENT "$INSTDIR\core\py\python3.dll" "$INSTDIR\python3.dll"
  CopyFiles /SILENT "$INSTDIR\core\py\vcruntime140.dll" "$INSTDIR\vcruntime140.dll"
  CopyFiles /SILENT "$INSTDIR\core\py\vcruntime140_1.dll" "$INSTDIR\vcruntime140_1.dll"
  ; 嵌入解释器可能在 main() 之前就初始化，并按 exe 目录推导 prefix/stdlib。
  ; 因此根目录必须自带 Lib/ 与 DLLs/，否则 "init_fs_encoding: failed to get codec"。
  CreateDirectory "$INSTDIR\Lib"
  CopyFiles /SILENT "$INSTDIR\core\py\Lib\*.*" "$INSTDIR\Lib"
  CreateDirectory "$INSTDIR\DLLs"
  CopyFiles /SILENT "$INSTDIR\core\py\DLLs\*.*" "$INSTDIR\DLLs"
!macroend
