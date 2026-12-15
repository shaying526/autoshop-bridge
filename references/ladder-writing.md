# 梯形图网络写入 / Edit LD networks

## 大接口项目 FB

闭态文件模式下，6.2 LiteST 项目 FB 支持 21 IN、8 OUT 的已识别标量布局。先创建 FB、声明接口并登记实例，再用 insert_project_call 指定 block、instance、目标空网络 network、使能 execute 和完整 pins 字典。按接口名逐一提供实参，局部 VAR 不传。实测 29 个 BOOL 引脚及 7 个局部变量，图形宽 4 高 34。后续网络若涉及 EXECUTE 移位则拒绝。库 MC 指令另用 insert_mc_rung。

## MAIN 中的运动控制库指令

Easy522 V4.12.0.3 普通 LD 6.2 闭态文件模式使用 ladder-network-plan / ladder-network-apply。先用 axis-read --project 工程.hcp --consumer MAIN.LD 核对已识别的轴名。使用准确轴名，勿根据轴编号推断从站。用 insert_network 创建空网后，再用 insert_mc_rung 写入一个触点及一个库指令框。无须用工程 FB 名称代替库指令。下例仅说明 JSON 形状，替换为目标工程实际绑定。

```json
{"op":"insert_mc_rung","network":17,"contact":"M950","instruction":"MC_Power","pins":{"Axis":"Axis_0","Status":"M0","Busy":"-","Error":"-","ErrorID":"-"}}
{"op":"insert_mc_rung","network":18,"contact":"M950","instruction":"MC_ReadActualPosition","pins":{"Axis":"Axis_0","Valid":"-","Busy":"-","Position":"D20","Error":"-","ErrorID":"-"}}
{"op":"insert_mc_rung","network":19,"contact":"M950","instruction":"MC_MoveAbsolute","pins":{"Axis":"Axis_0","Position":"E0","Velocity":"E5","Acceleration":"E3","Deceleration":"E3","CurveType":"K0","Direction":"K0","Done":"-","Busy":"-","CommandAborted":"-","Error":"-","ErrorID":"-"}}
```

每次只提交一条对象，按回读重新计划下一次。上例的触点和参数仅用于离线格式验证。前两条原生标签为 Enable，第三条为 Execute。必须显式提供各引脚，未用输出填 "-"。不自动推断触发沿、类型或轴关系。另可指定 contact_type。暂不支持编辑器、LD FB 或需移动 EXECUTE 登记的插入。完成后核对整图并按授权重新打开离线 F7，若基线变化则重新核对后复验。


末尾追加方式适用于 AutoShop V4.11.0.5 中已登记的梯形图 FB，且末尾保留一个默认空网络。支持追加常开触点驱动的 `MC_ResetFollowingError` 网络。触点接左母线，再接块的 `Execute`。块的其余七个引脚由清单指定。按编号删除的请求见下方「删除空网络或注释网络」。

以下 PowerShell 示例假定 `$bridge` 指向 Skill 的 `backend/autoshop_bridge_cli.py`，`$hcp` 是目标工程的完整 HCP 路径。计划、备份、回执放在工程目录外，使用新的输出路径。两种方式使用同一清单，分别在各自的工程副本执行。

`$request` 指向此 JSON 文件。

```json
{
  "title": "MC_ResetFollowingError",
  "instruction": "MC_ResetFollowingError",
  "execute": "Input.xResetFollowingErrorExe",
  "pins": {
    "Axis": "Axis",
    "BufferMode": 0,
    "Done": "Output.xResetFollowingErrorDone",
    "Busy": "Output.xResetFollowingErrorBusy",
    "CommandAborted": "Output.xResetFollowingErrorAborted",
    "Error": "Output.xResetFollowingErrorError",
    "ErrorID": "Output.iResetFollowingErrorID"
  }
}
```

变量和结构成员须已在目标工程中准备好。JSON 中的整数 `0` 会写成 AutoShop 梯形图常量 `K0`。预检检查受支持的原生布局，变量和引脚的类型语义交给 AutoShop 编译。

## 文件直改

正常保存并关闭整个工程。预检与应用分别持有独占 HCP 句柄，按 HCP 登记解析目标。审阅预检返回的 `native_sha256`、`network` 和 `plan_sha256`，然后把该计划的哈希传入 `$planHash`。

```powershell
python -B $bridge ladder-network-plan --mode file --project "$hcp" --program SingleAxisCtrl --changes "$request" --output "$plan"
python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$planHash" --backup-root "$backups" --experimental
```

`ladder_network_file_verified` 表示已生成唯一备份、原子替换目标文件、完整回读网络和引脚，并核对了非目标文件。再次打开工程后，可用 AutoShop 检查画布并编译。

### 在空网接入项目 LD 型 FB

在 V4.12.0.3 的独立 MAIN 或普通 LD 子程序中，选择有足够绘图区的已存在空网。用同工程直接登记的 LD 型 FB 和该类型的既有全局实例。当前覆盖六列八行布局的两入三出 BOOL／INT 接口。引脚按声明原名提交，AutoShop 保存顺序为输入组在前、输出组在后。一个常开触点从左母线驱动调用。实例继续使用原有状态。

```json
{
  "op": "insert_project_call",
  "network": 15,
  "block": "FB_Example",
  "instance": "fbExample",
  "execute": "M10",
  "pins": {"EnableCmd":"M10","ResetCmd":"M11","Code":"D10","Ready":"M12","Alarm":"M13"}
}
```

```powershell
$prepared = python -B $bridge ladder-network-plan --mode file --project "$hcp" --program MAIN --changes "$request" --output "$plan" | ConvertFrom-Json
python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$($prepared.plan_sha256)" --backup-root "$backups" --experimental
python -B $ldfile $native --section project-calls --limit 20
```

`$ldfile` 指解压包中的梯形图读取脚本，`$native` 为实际目标 `.LD` 文件。预检回执列出实际接口顺序、接线、定义与 FBI 摘要。闭态只写目标 LD，之后正常重开编译以分配实例地址。

同一命令也支持五列四行布局的一入一出 BOOL LiteST FB。若工程已有 LD 型 FB、尚无 LiteST FB，可先关闭工程，用 `offline-fb-plan/create` 建立首个 LiteST FB，再用离线声明流程准备接口和全局 FBI 实例。下例把一入一出的 FB 接入空网。普通 LD 子程序用 `--program` 指定实际子程序名。

```json
{"op":"insert_project_call","network":15,"block":"FB_SimpleCycle","instance":"fbSimpleCycle","execute":"M20","pins":{"EnableCmd":"M20","Ready":"M21"}}
```

两类布局也可用编辑器模式插入。准备本次的直接 HCP 登记基线，正常打开同一工程，保持目标 `$program` 的 LD 标签活动且干净。以下沿用相同的请求 JSON。计划及缓冲回执均使用新路径。

```powershell
$prepared = python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program "$program" --changes "$request" --pid $pidValue --registration-baseline "$registration" --output "$plan" | ConvertFrom-Json
$pending = python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$($prepared.plan_sha256)" --backup-root "$backups" --buffer-receipt "$buffer" --experimental | ConvertFrom-Json
python -B $bridge ladder-network-editor-save --receipt-file "$buffer" --expect-receipt-sha256 "$($pending.buffer_receipt_sha256)" --experimental
```

确认缓冲状态为 `ladder_network_buffer_verified` 后再保存。编辑器只将已核对的触点和带实参调用提交到目标空网，应用回执 `clipboard_restoration.verified_after_reopen` 表示原剪贴板格式和内容均已恢复。遇到未知剪贴板格式、会话变化或未保存内容时停止预检或应用。

### 在 LD FB 内接入本地实例调用

在 V4.12.0.3 Easy522 中，先保存并关闭工程。用 `offline-export`、`offline-check`、`offline-build` 和 `offline-apply` 在宿主 LD FB 建立本地 `VAR`。类型使用 HCP 中已准确登记的 6.2 LiteST FB 名，初值传 `null`，原生声明保留类型名大小写。

```json
{"schema":1,"targets":[{"file":"BridgeInnerCalls.FB","variable_operations":[{"op":"add","name":"localCycle","data_type":"FB_SimpleCycle","category":"VAR","type_kind":"function_block","initial_value":null,"comment":""}]}]}
```

工程已打开时，也可用 `editor-variables` 从声明表新增并显式保存，再为图形写入捕获新的工程登记基线。[编辑器声明示例](data-editing.md#在-ld-fb-的编辑器中新增本地实例)

然后沿用上面的文件或编辑器命令，`--program` 指定宿主 `BridgeInnerCalls`。调用使用一入一出的 BOOL 接口和唯一的同类型本地 `VAR`，预检在 `network.dependencies.local_instance` 报告原生声明摘要。全局 FBI 的同名实例无法通过这个检查。

```json
{"op":"insert_project_call","network":15,"block":"FB_SimpleCycle","instance":"localCycle","execute":"M20","pins":{"EnableCmd":"M20","Ready":"M21"}}
```

文件模式应用后核对 `ladder_network_file_verified`。编辑器模式先核对缓冲，再显式保存并核对 `ladder_network_editor_saved_verified`。用 `declarations-read` 检查本地实例，用梯形图读取脚本的 `--section project-calls` 检查宿主 `.FB` 的引脚和前置触点。宿主的其他图元和变量随完整回读核对。最后正常重开工程并运行 F7 或 `compile-run`。其他内部调用布局另行验收。

### 原位改项目 FB 引脚

`ladder-network-plan/apply` 的 `set_project_call_pin` 可在 V4.12.0.3 的独立 MAIN 或普通 LD 子程序修改已经配置的项目调用。覆盖一入一出 BOOL LiteST FB 和两入三出 BOOL／INT LD 型 FB。先用 `--section project-calls` 取得准确网络号、图元 ID、类型、实例、引脚名和原实参。

```json
{"op":"set_project_call_pin","network":15,"element_id":4301,"block":"FB_SimpleCycle","instance":"fbSimpleCycle","pin":"Ready","expected":"M21","value":"M222"}
```

V4.12.0.3 Easy522 的 LD FB 内部一入一出 BOOL LiteST FB 调用也支持改接。`--program` 指定宿主 LD FB，`instance` 填该宿主内按原样保存的本地 `VAR` 实例名。预检核对实例和接口。下例把输出改接到宿主的 BOOL 输出 `Done`。

```json
{"op":"set_project_call_pin","network":15,"element_id":4301,"block":"FB_SimpleCycle","instance":"localCycle","pin":"Ready","expected":"M21","value":"Done"}
```

闭态用文件直改命令。工具仅写目标 `.LD` 或 `.FB` 内的该引脚实参和同一记录的指令显示串。原类型、实例、其他引脚、上游条件、其他网、FB 声明和非目标文件都通过回读校验。

编辑器模式先按工程登记基线流程准备干净的活动 LD 标签。用 `--mode editor` 预检、指定 `--buffer-receipt` 应用，完成缓冲回读后再用 `ladder-network-editor-save` 显式保存。定位使用实际选中图元及原实参，回执分别显示缓冲和落盘状态。AutoShop 保存可重新编号连接，核对连接的两端及成员。输出引脚需要可写操作数，已实配形态的其他业务语义用 AutoShop 编译检查。

### 更新已改名的调用引脚

功能块声明已保存改名后，关闭工程。用 `--section project-calls` 确认仍使用旧名称的独立 LD 调用记录。`rename_project_call_pins` 核对指定图元、实例和已登记 FB 的当前接口，更新引脚名，保留实参、方向、原顺序和接线。下例的 `element_id`、`network` 和 `instance` 应来自当次读取。

```json
{"op":"rename_project_call_pins","network":15,"element_id":4301,"block":"BridgeBlankLdFb","instance":"fbLdCall","names":{"enableCmd":"goCmd","readyOut":"runOk"}}
```

沿用 `ladder-network-plan --mode file` 与 `ladder-network-apply --experimental`，以调用方程序为 `--program`。预检生成的计划摘要绑定该工程、原调用及当前 FB 接口。应用后回读实际引脚及连接，重开并编译。

### 为已有项目 FB 调用接新增输入

先保存 LiteST FB 接口。工程关闭后，用 `--section project-calls` 查各调用的网络号、图元 ID、类型、实例、引脚及当前实参。`add_project_call_input` 为指定调用接入已登记的第二个 BOOL 输入，适用于 V4.12.0.3 的独立 `MAIN.LD` 或 LD 子程序中一个常开触点接一入一出 LiteST FB 的原生布局。现有接线和实参通过完整回读核对，扩展后的调用须能装进原网络。

```json
{"op":"add_project_call_input","network":16,"element_id":4601,"block":"FB_SimpleCycle","instance":"fbSimpleCycle","pin":"Permit","value":"M24"}
```

以当前调用宿主为 `--program`，沿用 `ladder-network-plan --mode file` 及 `ladder-network-apply --experimental`。预检绑定已登记的 FB、全局实例、原引脚及目标网络；对其他调用分别确认。保存后以实际引脚回读为准，并重开编译。

### 同批修改接口和多处 LD 调用

用 `code-query --relation callers --include-ladder-calls` 查调用范围。关闭工程后，在同一份 `offline-*` 清单为 FB 提交声明及可选正文，并给每个选定的 `.LD` 文件列出 `ladder_operations`。即使 `.LD` 排在 FB 之前，预检也会以本批拟保存的 FB 接口核对新增引脚。下列网络号、图元和实参均须以本次读取结果为准。

```json
{"schema":1,"targets":[
  {"file":"FB_SimpleCycle.FB","variable_operations":[{"op":"add","category":"IN","name":"Permit","data_type":"BOOL","initial_value":"OFF","comment":""}]},
  {"file":"MAIN.LD","ladder_operations":[{"op":"add_project_call_input","network":16,"element_id":4601,"block":"FB_SimpleCycle","instance":"fbSimpleCycle","pin":"Permit","value":"M24"}]},
  {"file":"SBR_OnlyLD.LD","ladder_operations":[{"op":"add_project_call_input","network":15,"element_id":4301,"block":"FB_SimpleCycle","instance":"fbSimpleCycle","pin":"Permit","value":"M25"}]}
]}
```

沿用 `offline-export/check/build/apply`。每个目标文件只列一次，每批最多 100 条梯形图操作。`project_call_inputs` 列出已核对的旧引脚、新引脚及依赖。有拒绝项时，`error_context.operations` 按请求顺序报告可用项、失败项和原因，整批停止。应用前完成全部备份；如果写入中途停止，回执记录实际落盘文件，可用 `offline-restore` 在当前哈希吻合时恢复。显式检查其它宿主的调用，并在重开后执行全部编译。

### 删除空网络或注释网络

使用相同的 `--mode file` 预检及应用命令，替换请求 JSON。

```json
{
  "op": "delete",
  "first": 28,
  "last": 35
}
```

`first` 和 `last` 是写入前的网络编号，均包含在内。删除单个网络可只给 `first`。`network.deleted_networks` 列出各目标的原编号、标题和执行逻辑标志。当前范围是含续接网络的非首个三行空网或仅标题注释的网络。后续图元必须符合已验证的行号与记录布局。含执行逻辑的选区、首尾边界、内嵌 ST 和未知布局均在预检停止。文件模式兼容已识别的旧 LD FB 归档和 V4.12.0.3 的 6.2 梯形图归档。

V4.12.0.3 的编辑器模式使用同一清单和 `--mode editor`、`--pid`、`--registration-baseline`。工程及活动标签须干净。应用以原编号从大到小逐网删除，逐次核对完整缓冲，再用 `ladder-network-editor-save` 显式保存，回读落盘图元、引脚、连线及声明。若部分失败，`deleted_networks_verified` 列出已验证删除的原编号，`attempted_original_network` 标出最近派发项，`backup` 和 `disk_content_changed` 用于确认可恢复的原件及实际磁盘状态。检查当前缓冲再决定如何续作。

### 删除含执行逻辑的网络

AutoShop V4.12.0.3 的已识别 6.2 梯形图可用 `include_logic: true` 删除已验证的活网及首尾网。仍使用变更前的一基网号。`first` 和 `last` 包含端点，省略 `last` 时选择一个网。预检给出每个选中网的标题、将删除的图元和连接编号，以及后续网的行位移。工程需保留至少一个网络。跨网接线或无法核对的原生登记会在预检拒绝。

```json
{"op":"delete","first":2,"last":3,"include_logic":true}
```

闭态沿用文件模式预检与应用命令。编辑器使用已登记且活动的干净目标标签，按原网号从大到小执行。每次从实时视图核对网号，整图在显式保存后回读。编辑器的这个入口须在应用命令中指定 `--save`。部分失败回执记录已定位的网号、最后派发的网号、保存状态和原件备份。

普通 LD 子程序或梯形图 FB 涉及删除或顺移 EXECUTE 时，`network.execute_registration` 列出被移除的引用和幸存块的新旧坐标。删空网也可能顺移 EXECUTE。闭态 `pair_verified=true` 表示目标原生图和 HCP 均通过配对回读。`landed` 给出两个文件的实际状态。需要撤回时，用应用回执中的绝对 `backup` 路径新建请求 `{"op":"restore_execute_delete","backup":"<绝对路径>"}`，重新预检及应用。两份当前文件必须匹配备份记录的同一阶段。

```powershell
$prepared = python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program SBR_DemoLadder --pid $pidValue --registration-baseline "$registration" --changes "$request" --output "$plan" | ConvertFrom-Json
$saved = python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 $prepared.plan_sha256 --backup-root "$backups" --save --experimental | ConvertFrom-Json
```

若应用返回 `ladder_network_editor_registration_pending`，在授权内正常关闭工程，再确认直接 HCP。确认回执列出实际删除的引用及仍保有旧登记坐标的幸存块。

```powershell
python -B $bridge ladder-network-execute-confirm --receipt-file $saved.registration_receipt --expect-receipt-sha256 $saved.registration_receipt_sha256
```

保存可重编号幸存连接；以图元成员和原生记录判断同一接线。F7 可重新生成已观察的辅助行缓存。只有可核对的原生回写变化归入编译产物，所有其他输入变化继续单列。

### 移动或复制已有网络

在同一个 V4.12.0.3 的已识别 6.2 梯形图中执行。源网络和锚点均按写入前的一基编号和完整原标题选择。`position` 取 `before` 或 `after`。移动保留原接线并调整影响范围内的网号。复制保留源网，在锚点位置增加一份同标题、同操作数和同接线的新网。文件模式在工程关闭后运行，已支持识别的触点、普通或 SET／RST 线圈及标题注释布局。

```json
{"op":"move_network","network":2,"anchor_network":1,"position":"before","expected_title":"动作输出","expected_anchor_title":"启动条件"}
```

```json
{"op":"copy_network","network":2,"anchor_network":3,"position":"before","expected_title":"动作输出","expected_anchor_title":"备用"}
```

```powershell
$prepared = python -B $bridge ladder-network-plan --mode file --project "$hcp" --program SBR_DemoLadder --changes "$request" --output "$plan" | ConvertFrom-Json
python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 $prepared.plan_sha256 --backup-root "$backups" --experimental
```

预检的 `network.execution_order` 列出原网号、新网号、标题、目标行号及复制标志。`connections_allocated` 为文件候选中复制分配的连接数量。复制前核对同一输出在两个网中的执行顺序。应用校验整图、连接成员及非目标文件。普通 LD 和梯形图 FB 中，涉及 EXECUTE 坐标变化时，`network.execute_registration` 列出原引用及每块的新旧坐标。闭态应用配对写入梯形图和 HCP。撤回使用新的请求 `{"op":"restore_execute_network_reuse","backup":"<应用回执中的绝对备份目录>"}` 重新预检和应用。两份文件的当前哈希须匹配备份记录中的同一阶段。

移动含 EXECUTE 的源网时，`network.moved_source_execute` 列出被移动源网的原引用。文件模式可跨已识别的其他 EXECUTE 网，保持引用、正文及原接线。编辑器模式支持跨标题空网和可重建的串联触点线圈网，按 `network.editor_steps.iterations` 核对并逐网交换，最终一次显式保存。跨另一个 EXECUTE 使用闭态文件模式。

要复制源网中的 EXECUTE，仍使用上面的 `copy_network` 请求，`network` 指向原执行网。V4.12.0.3 支持普通 LD／梯形图 FB 中已识别的单个常开触点接首执行行的单个 EXECUTE。原网、标题、条件、接线和中文正文均回读核对。`network.copied_execute` 包含原引用、正文摘要、目标坐标和闭态候选新引用。文件模式配对写入新子登记与其他坐标变化，可用同一条恢复命令撤回。编辑器用原生控件一次保存，实际新引用见结果 `network.reference`。

编辑器路径使用已登记、干净且活动的目标标签。用于三行空网及串联触点线圈网时，`network.editor_steps` 列出实时锚点和重建指令。移动在重建并逐格读回后核对原网的新编号，再删除原网。显式 `--save` 后完整读取原生文件并核对全部网络、接线及非目标文件。

```powershell
$prepared = python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program SBR_DemoLadder --pid $pidValue --registration-baseline "$registration" --changes "$request" --output "$plan" | ConvertFrom-Json
$saved = python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 $prepared.plan_sha256 --backup-root "$backups" --save --experimental | ConvertFrom-Json
```

若 `$saved.status` 为 `ladder_network_editor_registration_pending`，在授权内正常关闭工程后用回执确认登记。`existing_coordinates_pending` 列出 AutoShop 保存时保留的旧坐标，可在重开 F7 后核对最终值。

```powershell
python -B $bridge ladder-network-execute-confirm --receipt-file $saved.registration_receipt --expect-receipt-sha256 $saved.registration_receipt_sha256
```

### 复用串并联混合网络

AutoShop V4.12.0.3 Easy522 的 6.2 档案可复用两路或三路并联后接一只单列常开或常闭公共触点的网络，也可复用一条并联支路内串接单列触点的网络。用原网号、完整标题和目标锚点预检 `move_network` 或 `copy_network`。`network.mixed_parallel_branches` 列出支路数。

```json
{"op":"copy_network","network":1,"expected_title":"启动支路","anchor_network":3,"expected_anchor_title":"输出检查","position":"before"}
```

跨对象复制在同一请求里提供 `source_program`，可用 `operand_map` 显式替换原触点和线圈操作数。文件模式要求目标工程关闭。编辑器模式使用活动目标标签、可恢复的剪贴板和显式 `--save`。保存后回读全部网络和连接。若回执含 HCP 待确认项，正常关闭后运行 `ladder-network-execute-confirm`，再通过重开 F7 核对编译写回。

### 同工程跨对象复制普通网络

`--program` 指定目标对象，`source_program` 指定同工程内的源对象。`network` 和 `expected_title` 核对源网号及标题，`anchor_network` 和 `expected_anchor_title` 核对目标原网号及标题。指令支持已识别的 6.2 标题空网、单至三个串联触点与普通或 SET／RST 线圈，以及两只或三只并联触点合流接一个普通线圈。目标布局按该宿主的原生宽度重新构造。并联触点可为常开、常闭、上升沿或下降沿，操作数及线圈名称最多 13 个字符。预检的 `network.parallel_rung` 提供各支路、线圈和汇合组。

```json
{"op":"copy_network","source_program":"SBR_OnlyLD","network":19,"expected_title":"网络注释","anchor_network":9,"expected_anchor_title":"网络注释","position":"before","operand_map":{"M8000":"xEnableExtendedRequest","M906":"xConveyorReadyOutput"}}
```

```json
{"op":"copy_network","source_program":"SBR_OnlyLD","network":24,"expected_title":"跨对象并联样本","anchor_network":10,"expected_anchor_title":"编辑器改名保留执行块","position":"before","operand_map":{"M872":"M873"}}
```

有相同软元件或计划保留同名变量时可以省略 `operand_map`。需要换名时，按源触点或线圈的完整操作数映射。按预检的 `network.operand_bindings` 核对目标变量，源对象身份及哈希见 `network.source_object`。应用前核对整个工程快照。先补齐目标命名变量声明，再在 AutoShop 执行编译确认。

```powershell
$plan = python -B $bridge ladder-network-plan --mode file --project "$hcp" --program BridgeBlankLdFb --changes "$request" --output "$planOut" | ConvertFrom-Json
python -B $bridge ladder-network-apply --plan-file "$planOut" --expect-plan-sha256 $plan.plan_sha256 --backup-root "$backups" --experimental
```

编辑器预检增加 `--mode editor --pid` 和 `--registration-baseline`，在已打开并激活的目标标签应用 `--save`。源对象可以保持关闭。如果预检出现 `execute_registration`，文件写入涉及目标图及 HCP，撤回使用 `restore_execute_network_reuse`。编辑器返回登记回执时正常关闭工程后确认。只改目标图的闭态应用，可以按回执中的唯一备份使用 `restore`。

两支并联网可在两种模式下复制到已识别的锚网前后，也可在同一梯形图内复制或移动。编辑器在中间插入时增加一个原生绘图行，检查新增网和顺移后的下一网，再录入触点及线圈，用原生竖线命令连接两支。显式保存后重新解析完整图和连接。

三支并联网可在支持整图回读的活动标签内复制或移动。中间插入时预留七个绘图单位。移动先完整核对插入的网络，再删除原位置并核对最终图。编辑器保存使用 `--save`，回执报告保存后的原生连接和实际编号变化。含 EXECUTE 的目标可复制三路网络，先核对新网四个操作数，完整接线在原生保存后验证。收到登记待确认回执时，正常关闭后执行 `ladder-network-execute-confirm`。在含 EXECUTE 的同一图内移动三路网络使用文件模式。

### 跨工程复制网络

在上述 `copy_network` 请求中同时填写 `source_project` 和 `source_program`。源工程用绝对 HCP 路径指定，并保持关闭。目标照常由 `--project` 和 `--program` 指定。文件及编辑器两模式可复制受支持的空网、普通串联网、两支或三支并联网及单 EXECUTE 源网。

下面将源 LD FB 的第 15 网复制到目标第 15 网之前，重绑中支路与线圈。目标工程由 `ladder-network-plan` 指定。预检会固定两个工程的文件摘要，为新网预留七个绘图单位，并列出重绑后的操作数及合流连接。编辑器模式在目标标签应用 `--save` 前需要可完整恢复的剪贴板。

```json
{"op":"copy_network","source_project":"C:/PLC/Source/Fixture.hcp","source_program":"SourceFb","network":15,"anchor_network":15,"position":"before","expected_title":"网络注释","expected_anchor_title":"目标锚点","operand_map":{"M921":"M925","M923":"M926"}}
```

```json
{"op":"copy_network","source_project":"C:/AutoShopTests/Source/BaseLD.hcp","source_program":"SBR_OnlyLD","network":2,"expected_title":"跨对象并联样本","anchor_network":2,"expected_anchor_title":"网络注释","position":"before","operand_map":{"M883":"M890"}}
```

`network.source_object` 列出源 HCP、源档案和工程文件清单的摘要。源 HCP 与档案在每阶段保持只读独占，批准后发现源文件有变化会停止应用。把计划、备份及回执放在两个工程目录外。变量及实例沿用目标工程的定义，操作数用 `operand_map` 显式调整。EXECUTE 正文按原文复制，目标新分配本工程的子登记。编辑器保存后需关闭确认时，继续让源工程保持关闭。

### 复制项目 FB 调用网

支持一个常开触点接一个已绑定的项目 FB 调用。一入一出 LiteST FB 和两入三出 LD FB 均已验闭态与编辑器插入，按原有引脚名称、方向和类型核对源与目标定义。目标已有实例位于适用的全局 FBI 或本地 VAR，`target_instance` 显式选择同类型实例。省略时沿用源实例名。`operand_map` 重绑触点和实参，同名操作数会同时映射。预检返回 `network.project_call` 及两侧定义和实例证据。

```json
{"op":"copy_network","source_program":"SBR_Source","network":15,"expected_title":"网络注释","anchor_network":2,"expected_anchor_title":"网络注释","position":"before","target_instance":"fbCycleTwo","operand_map":{"M20":"M930","M21":"M931"}}
```

同图复制移除 `source_program`，跨工程复制另填 `source_project`。编辑器需要能够完整恢复系统剪贴板，遇图片及不受支持的 OLE 格式会在标题写入前停止。

### 同工程跨对象复制 EXECUTE 网络

`copy_network` 使用相同的 `source_program`、源网和目标锚点字段。支持同工程 V4.12.0.3 普通 LD 和梯形图 FB 的 6.2 原生布局中，单个常开触点接首执行行的单个 EXECUTE。`operand_map` 可以替换目标触点，复制的正文保留原变量名、中文注释和空行。目标 FB 的触点填写已观察的单列操作数，最多 13 个字符。

```json
{"op":"copy_network","source_program":"SBR_OnlyLD","network":5,"expected_title":"编辑器改名保留执行块","anchor_network":10,"expected_anchor_title":"编辑器改名保留执行块","position":"before","operand_map":{"M8000":"enableCmd"}}
```

预检的 `source_object` 记录源哈希、父登记及选定 EXECUTE 登记号。`copied_execute` 记录原引用、全文摘要和目标候选引用。闭态配对写入目标图和 HCP，撤回使用 `restore_execute_network_reuse`。编辑器显式 `--save` 后，以 `network.reference` 的实际新引用为准，正常关闭后用 `ladder-network-execute-confirm` 确认登记，再重开 F7 核对目标正文所用符号。

### 修改已有网络标题

AutoShop V4.12.0.3 的已识别 6.2 归档支持在 MAIN、普通 LD 子程序或 LD 型 FB 中改已有标题。用准确的程序名、一基网络号和原文定位。新标题为单行，原题为空时 `expected_title` 填空字符串。

```json
{"op":"set_network_title","network":16,"expected_title":"网络注释","title":"工位周期调用"}
```

使用本页的 `ladder-network-plan` 和 `ladder-network-apply` 命令，将 `--program` 改为目标程序名并使用此清单。文件模式要求整个工程已关闭，只替换原生网络头的标题文本。编辑器模式要求登记基线及活动的干净标签。预检回显 `editor_binding=selected_title` 时，在应用命令中使用 `--save`。工具核对选中网号及标题对话框的原值，再提交新值。含 EXECUTE 的普通 LD 和 LD FB 支持此流程。其他已支持的标题编辑可以先验证缓冲，再用 `ladder-network-editor-save` 显式保存。

保存后的完整原生回读核对原网络位置、图元、引脚、接线、EXECUTE 正文和 FB 声明。原生连接编号变化在 `native_connection_renumbering` 列出，按成员及接线核对。

### 在指定网络前后插入空网

V4.12.0.3 的 `insert_network` 支持在已识别的独立 MAIN、普通 LD 或梯形图 FB 中插入带标题的空网。先读网络号和原标题，以一基原网络号提交锚点。末尾追加使用末网号与 `position: "after"`。可识别的末网包括空网，以及常开触点串联普通线圈、无参 CALL、项目 FB 调用或 EXECUTE 的对应布局。网间插入顺移后续网络。普通 LD 和梯形图 FB 的 6.2 布局可配对迁移受影响的 EXECUTE 子登记，预检列出引用和坐标变化。未知布局在预检停止。

```json
{"op":"insert_network","network":14,"position":"after","expected_title":"网络注释","title":"工位调度预留"}
```

`position` 为 `before` 或 `after`。预检给出新网络号、原生行和受影响的网络及图元数量。使用新的 `$plan` 路径，正常关闭整工程后执行文件模式。

```powershell
$planHash = (python -B $bridge ladder-network-plan --mode file --project "$hcp" --program MAIN --changes "$request" --output "$plan" | ConvertFrom-Json).plan_sha256
python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$planHash" --backup-root "$backups" --experimental
```

文件模式如需撤回配对插网，用应用回执中的 `backup` 路径创建 `{"op":"restore_execute_insert_network","backup":"<绝对路径>"}`，重新预检和应用。两个文件的当前哈希须同时匹配备份中记录的阶段。

编辑器模式先在工程关闭时捕获 `$registration`，正常重开并激活干净的目标标签。预检回显 `editor_binding=selected_insert` 或 `selected_tail` 时，应用传 `--save`，由工具核对选中的网络、保存和完整原生回读。若回执为 `ladder_network_editor_registration_pending`，正常关闭项目后确认 HCP。`existing_coordinates_pending` 列出 AutoShop 保存时仍沿用的已知旧坐标，重开 F7 后可核对最终登记。

```powershell
$planHash = (python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program "$program" --pid $asPid --registration-baseline "$registration" --changes "$request" --output "$plan" | ConvertFrom-Json).plan_sha256
$saved = python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$planHash" --backup-root "$backups" --save --experimental | ConvertFrom-Json
# 保存后正常关闭项目，再确认配对登记。
python -B $bridge ladder-network-execute-confirm --receipt-file $saved.registration_receipt --expect-receipt-sha256 $saved.registration_receipt_sha256
```

其他已支持的独立 LD 插网可用新的 `$plan` 和 `$buffer` 路径，将缓冲验证和显式保存分两步执行。

```powershell
$planHash = (python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program MAIN --pid $asPid --registration-baseline "$registration" --changes "$request" --output "$plan" | ConvertFrom-Json).plan_sha256
$bufferHash = (python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$planHash" --backup-root "$backups" --buffer-receipt "$buffer" --experimental | ConvertFrom-Json).buffer_receipt_sha256
python -B $bridge ladder-network-editor-save --receipt-file "$buffer" --expect-receipt-sha256 "$bufferHash" --experimental
```

末网追加示例中的 `$program` 可填普通 LD 或梯形图 FB 的工程登记名。以下步骤使用上面的 JSON，并把 `network` 改为目标末网号。

```powershell
$planHash = (python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program "$program" --pid $pidValue --registration-baseline "$registration" --changes "$request" --output "$plan" | ConvertFrom-Json).plan_sha256
python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$planHash" --backup-root "$backups" --save --experimental
```

保存后核对原生整图及非目标文件。AutoShop 可能重分配内部连接编号及清理旧编译产物，回执分别核对连接成员及识别到的清理文件。F7 可重新生成辅助行缓存，编译回执以当轮状态为准。

### MAIN.LD 末尾追加子程序调用

关闭整个工程后，使用 `ladder-network-plan --mode file` 和 `ladder-network-apply`，将目标程序指定为 `MAIN`。`subprogram` 使用同一 HCP 中已登记的普通 LD 或 LiteST 子程序的准确名称。新 LiteST 可先用 `offline-st-plan/create` 生成并登记。

```json
{
  "op": "append_call",
  "title": "周期调用",
  "subprogram": "SBR_CycleTask",
  "execute": "M8000"
}
```

V4.12.0.3 的 6.2 归档在文件模式已验两种末网，分别为默认空网和一个常开触点接无参数非脉冲 CALL。新网从左母线经 `execute` 指定的单个常开触点连接至 CALL。预检把 MAIN 和子程序文件纳入同一哈希基线，LiteST 结果的 `network.callee` 列出文件、登记号和 SHA-256。用独立梯形图读取入口核对新增网、上游触点和原有调用，再重开编译。

V4.12.0.3 编辑器模式已验在现有末网为单触点无参 CALL 的 MAIN 中继续追加。先保存关闭工程并捕获 `$registration`，正常打开同一路径，再把干净的 `MAIN` 标签设为活动页。使用同一 `append_call` 请求。

```powershell
$planned = python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program MAIN --changes "$request" --pid $pidValue --registration-baseline "$registration" --output "$plan" | ConvertFrom-Json
$pending = python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$($planned.plan_sha256)" --backup-root "$backups" --buffer-receipt "$buffer" --experimental | ConvertFrom-Json
python -B $bridge ladder-network-editor-save --receipt-file "$buffer" --expect-receipt-sha256 "$($pending.buffer_receipt_sha256)" --experimental
```

确认 `ladder_network_buffer_verified` 后再显式保存。核对保存回执的 `network.call`、`network.callee` 及非目标保护结果。AutoShop 保存时移除的 `Compile/MAIN.compile` 和 `steps.dat` 会单列为 `native_generated_file_invalidations`。其它非目标文件变更会停止。按已授权工程流程关闭后回读，再重开编译。

### 原位切换普通触点

先用读取脚本的 `--section network` 取目标网络和图元 ID。涉及同名支路时，再用 `--section calls` 核对上游图元，建议将已确认的下游调用名写在 `expected_calls` 中。闭态用 `ladder-network-plan --mode file` 和 `ladder-network-apply` 调用。V4.12.0.3 的编辑器用 `--mode editor` 和已确认的 PID、登记基线及干净活动标签，提交前从当前单元格核对图元 ID、位置、操作数及原类型。编辑器支持单个符号或结构成员操作数。可生成缓冲回执，再用 `ladder-network-editor-save` 显式保存。

```json
{
  "op": "set_contact",
  "network": 3,
  "element_id": 301,
  "operand": "M8000",
  "expected": "normally_open",
  "value": "normally_closed",
  "expected_calls": ["SBR_Example"]
}
```

网络号、ID、操作数和原类型必须精确匹配。也支持切回 `normally_open`。省略 `expected_calls` 时仍需其他四项身份，回执始终列出解析到的下游调用。范围为已观察的独立主程序或 LD 子程序 6.2 原生格式的普通触点，原位置、连线和其他记录在完整回读中核对。

对已登记的 LD FB，将 `--program` 指向准确 FB 名，如 `SingleAxisCtrl`。V4.12.0.3 编辑器要求 6.2 归档及可完整核对的图形。已观察到编辑器会清除目标记录中的一个非零原生标记，带该标记的图元请使用闭态文件模式。计划和保存回读核对 FB 声明，含内嵌 EXECUTE 的整图编辑仍受独立检查。

### 原位改普通触点或线圈操作数

同一 `ladder-network-plan/apply` 入口接受 `set_operand`。`kind` 取 `normally_open`、`normally_closed` 或 `ordinary_coil`。`expected` 和 `value` 分别给出原操作数及新操作数。原类型和连接全程核对。涉及同名支路时可加 `expected_calls`，与读取的下游调用全名逐一核对。

```json
{"op":"set_operand","network":14,"element_id":27400,"kind":"normally_open","expected":"M8000","value":"M8001","expected_calls":["SBR_小Z1轴","SBR_小Z2轴","SBR_小Z3轴"]}
```

文件模式要求整工程关闭。编辑器模式要求精确登记和干净活动标签，提交前从实际选区再次核对图元。可生成独立缓冲回执，用 `ladder-network-editor-save` 显式保存并读取原生结果。

LD FB 的原位换操作数要求新旧文本位于同一已识别显示宽度范围，并保留已有图元宽度。若图元携带不能安全迁移的原生映射值，预检会停止。需要撤回时，关闭工程后提交 `restore` 及该对象的唯一备份。

### 在 MAIN.LD 已有空网接入子程序调用

请求用变更前的网络号指定只含网头的已有空网。`subprogram` 是同工程准确登记的普通 LD 或 LiteST 子程序。`execute` 是接左母线的单个常开触点。原网标题、所有网号和其他网的图元及接线继续保留。

```json
{"op":"insert_call","network":15,"subprogram":"SBR_Dispatch","execute":"M8000"}
```

使用上一节 `ladder-network-plan/apply` 的文件或编辑器调用，将 `$request` 指向这个请求。编辑器模式先确认干净的活动 MAIN 标签，验证触点和 CALL 缓冲后，再使用 `ladder-network-editor-save` 显式保存。文件模式应用后可用 `restore` 和本次唯一备份恢复。重开工程并用 `--section calls` 检查目标、网号、触点及原有调用。

### 更换 MAIN.LD 已有无参 CALL 的目标

使用 `--section calls` 取得实际网络、图元 ID 和原子程序名。`expected` 填写准确的原目标，`subprogram` 填写同工程已登记的普通 LD 或 LiteST。可从目标回执确认原名、新名、上游触点及新子程序的文件摘要。若改名使块加宽，预检会核对绘图空间。原位置、触点及连线继续保留。

```json
{"op":"set_call_target","network":17,"element_id":28701,"expected":"SBR_Lda","subprogram":"SBR_离线子程序"}
```

文件模式与编辑器模式沿用 `ladder-network-plan/apply`。编辑器通过既有 CALL 的“调用子程序”选择器提交，先验证当前选择和非脉冲状态，选定新目标后回读整图。需要单独保存时生成缓冲回执，再执行 `ladder-network-editor-save`。

### 替换既有 EXECUTE 的内嵌 LiteST

用读取脚本的 `--section network` 获取图元 ID、`embedded_st.reference` 和 `embedded_st.source_sha256`。用实际值生成请求，将 `source` 填为完整 UTF-8 正文。文件模式先关闭工程，将 `--program` 指向目标 LD 或梯形图 FB。

```json
{
  "op": "replace_embedded_st",
  "network": 1,
  "element_id": 101,
  "reference": "_STB67",
  "expected_source_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "source": "(* 中文注释 *)\nResult := Enable;"
}
```

示例中的摘要用实际读到的值替换。支持已观察的独立 LD 6.2 和梯形图 FB 内层 6.1／6.2 归档，最多 1000 行、65533 个 UTF-8 字节。完整核对图元、接线及非目标文件，梯形图 FB 另核对其声明和 HCP 子登记。FB 子登记的行列均为 `-1` 时，以准确父登记、唯一引用和原生图形坐标定位。重开工程核对正文并编译。AutoShop 将 FB 内层归档从 6.1 重存为 6.2 时，可核对的变化在回执中列出。

在 V4.12.0.3 的普通 LD 子程序或 LD FB 编辑器中，同一份请求可用于单个或多个已登记 EXECUTE。先获取关态登记基线，再打开工程并使目标标签处于活动状态。多个块时，目标应位于网络的首执行行和第 2 列，对应原生 `column_raw=1`。预检核对选区网号、控件位置和完整旧正文，即使两个块的正文相同也可定位。通过原生控件写入，无需粘贴。存在其他未保存内容或无法核对控件位置时，预检停止。

```powershell
$prepared = python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program SBR_DemoLadder --pid $pidValue --registration-baseline "$registration" --changes "$request" --output "$plan" | ConvertFrom-Json
$buffered = python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 $prepared.plan_sha256 --backup-root "$backups" --buffer-receipt "$bufferReceipt" --experimental | ConvertFrom-Json
python -B $bridge ladder-network-editor-save --receipt-file "$bufferReceipt" --expect-receipt-sha256 $buffered.buffer_receipt_sha256 --experimental
```

`ladder_network_buffer_verified` 表示新正文已回读，磁盘仍是预检版本。`ladder_network_editor_saved_verified` 表示磁盘和编辑器也已回读，并核对所有原生记录。AutoShop 保存时可能重新编号连接，回执列出已确认保持原接线的编号变化。应用传 `--save` 可在同一命令中显式保存。

<a id="在普通-ld-空网插入-execute"></a>

### 在空网插入 EXECUTE

`network` 为变更前的网络号，从 1 开始。可使用已登记的普通 LD 子程序或梯形图 FB，原生图须为已识别的 6.2 归档。所选网络只含空网头或标题。`contact` 是接至左母线的常开触点操作数，`source` 是完整 UTF-8 LiteST 正文。空间不足时，后续图元、连线和已有 EXECUTE 行登记按需要顺移。文件模式先关闭整个工程。编辑梯形图 FB 时，`--program` 填 FB 的登记名，例如 `BridgeBlankLdFb`。

```json
{"op":"insert_execute","network":3,"contact":"M8000","source":"(* 演示 *)\nM992 := TRUE;\n"}
```

```powershell
$prepared = python -B $bridge ladder-network-plan --mode file --project "$hcp" --program SBR_DemoLadder --changes "$request" --output "$plan" | ConvertFrom-Json
python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 $prepared.plan_sha256 --backup-root "$backupRoot" --experimental
```

计划列出新引用、行列、移动图元数和已有 EXECUTE 的行变化。应用回执的 `pair_verified` 确认目标 `.LD` 或 `.FB` 与 HCP 的完整回读，`landed` 分别给出两份文件的可见落盘结果。后续网存在无法安全移动的图元或辅助记录时，预检会保留原件并给出原因。

需要撤回时，新建请求 `{"op":"restore_execute_insert","backup":"<应用回执的绝对 backup 路径>"}`，重新预检再应用。先撤回最近一次插入。恢复要求当前图形文件和 HCP 均与所选备份记录的同一阶段匹配。AutoShop 此后的保存或编译可能更新原生文件，导致该备份无法直接应用。

编辑器模式使用已登记、干净且活动的普通 LD 或梯形图 FB 标签及相同请求。`--save` 显式保存新执行块的正文、目标图形文件和工程登记。应用回执包含目标图形文件、HCP 和镜像备份，以及保存后的原生图核对。只写入从空网插入后出现的新编辑控件。

```powershell
$prepared = python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program SBR_DemoLadder --pid $pidValue --registration-baseline "$registration" --changes "$request" --output "$plan" | ConvertFrom-Json
$saved = python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 $prepared.plan_sha256 --backup-root "$backupRoot" --save --experimental | ConvertFrom-Json
```

`ladder_network_editor_registration_pending` 表示原生图已验证且工程保存命令已返回。确认直接 HCP 需要在授权内正常关闭工程。先核对配对，再重开做 F7。保存后的 HCP 子登记可使用空 Alias 和 `-1/-1`。普通 LD 已观察到编译补齐实际坐标。梯形图 FB 的子登记匹配原生引用后，编译仍可能保留成对未设坐标。

```powershell
python -B $bridge ladder-network-execute-confirm --receipt-file $saved.registration_receipt --expect-receipt-sha256 $saved.registration_receipt_sha256
```

`ladder_network_editor_registration_verified` 和 `pair_verified=true` 确认目标原生图、HCP 子登记和非目标文件。已有块顺移时，HCP 在 F7 前可保留经核对的原坐标，回执在 `registration.existing_coordinates_pending` 列出旧坐标和原生图中的实际坐标。F7 后重新读取工程，核对登记与原生图。若应用返回 `partial`，以其中的 `phase`、`save_dispatched`、`project_save_dispatched`、已读回的原生摘要和备份定位现场。上述 `restore_execute_insert` 针对文件模式的已核对配对备份。

### 关闭工程恢复独立 LD

从此前文件模式应用的 `backup` 回执中取得备份目录。恢复请求使用该绝对路径，目录须包含原始文件和与目标身份一致的备份元数据。

```json
{
  "op": "restore",
  "backup": "C:/Results/ladder-backups/example-run"
}
```

关闭工程，将请求保存到 `$request`。例如恢复登记的主程序时执行以下两步，在应用时传入预检返回的 `plan_sha256`。

```powershell
python -B $bridge ladder-network-plan --mode file --project "$hcp" --program MAIN --changes "$request" --output "$plan"
python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$planHash" --backup-root "$backups" --experimental
```

主程序和普通 LD 子程序均以 HCP 中的准确登记定位。预检列出两版的网络、图元和连接总数及目标哈希。应用先为当前文件创建唯一备份，再恢复原件的全部字节，回执为 `ladder_network_file_restored`。内容已一致时报 `ladder_network_file_unchanged`。工程占用、哈希漂移或备份身份不符时停止。恢复多个目标时，完成一项再为下一项生成新计划。完成后可重开及编译，AutoShop 可能重新序列化文件。

## 在普通 LD 空网接常开触点和线圈

V4.12.0.3 的 `insert_coil_rung` 在已登记的 6.2 MAIN 或普通 LD 子程序中选择一个已存在的空网。下面的请求将左母线经常开触点 `M8000` 接到普通线圈 `M999`。保持原网络标题、位置以及其余网络和接线。操作数按当前工程提供。操作主程序时，在下方命令中使用 `--program MAIN`，并填写 MAIN 实际存在的空网编号。

同一入口也支持已登记的 6.2 LD 型 FB。在下方命令将 `--program` 换为准确的 FB 名称，`contact` 和 `coil` 可使用接口声明的 BOOL 名称。例如把 `enableCmd` 接到 `readyOut`。FB 的已观察单列和双列操作数会选择相应线圈列。其余网络和已有声明继续核对。编辑器缓冲及保存回执的 `network.connection` 分别来自本阶段的实时图和原生文件，因为 AutoShop 可能在加载或保存时重编号。

```json
{"op":"insert_coil_rung","network":1,"contact":"M8000","coil":"M999"}
```

文件模式先保存关闭整个工程。将请求存入工程外的 `$request`，为计划和备份提供工程外路径。

```powershell
$prepared = python -B $bridge ladder-network-plan --mode file --project "$hcp" --program SBR_DemoLadder --changes "$request" --output "$plan" | ConvertFrom-Json
python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$($prepared.plan_sha256)" --backup-root "$backups" --experimental
```

编辑器模式先在关闭工程时捕获直接 HCP 的 `$registration`，正常重开并把对应 LD 标签置为活动页。按本节请求使用编辑器计划和新缓冲回执。

```powershell
$prepared = python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program SBR_DemoLadder --changes "$request" --pid $pidValue --registration-baseline "$registration" --output "$plan" | ConvertFrom-Json
$pending = python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$($prepared.plan_sha256)" --backup-root "$backups" --buffer-receipt "$buffer" --experimental | ConvertFrom-Json
python -B $bridge ladder-network-editor-save --receipt-file "$buffer" --expect-receipt-sha256 "$($pending.buffer_receipt_sha256)" --experimental
```

收到 `ladder_network_buffer_verified` 后再派发显式保存。只读核对 `network.contact`、`network.coil`、目标及非目标哈希。AutoShop 保存时可能移除该子程序的 `Compile/<名称>.compile` 与 `steps.dat`，回执单列 `native_generated_file_invalidations`。其他文件变化仍会停止。编辑器整图读回需要受支持的剪贴板格式，读取后核对其恢复。已有执行逻辑的网、未知布局、复杂分支及块接线使用各自已验证的入口。

### 在空网串联常开和常闭触点

MAIN、普通 LD 子程序和 6.2 LD FB 可用同一命令。将单条 `contact` 改为有序的 `contacts` 数组，传一至三只常开或常闭触点，与一个普通线圈串联。触点和线圈使用最多 13 字符的单个操作数。数组顺序是从左母线到线圈的接线顺序。

```json
{"op":"insert_coil_rung","network":3,"contacts":[
  {"operand":"M20","type":"normally_open"},
  {"operand":"M21","type":"normally_closed"},
  {"operand":"M22","type":"normally_open"}
],"coil":"M23"}
```

沿用本节文件或编辑器命令。回执的 `network.contacts` 含各触点图元 ID，`network.connections` 按接线顺序给出实际连接 ID。编辑器逐次核对已插入的触点，再添加线圈。若停止，`inserted_contacts_verified` 给出最后确认的触点数量，判断当前缓冲后再继续。保存后的回读按图元和连接成员核对，同时保留非目标网络及 LD FB 声明。

### 在空网并联两只触点

用 `parallel_contacts` 指定上、下两只常开或常闭触点。每只单列触点都从左母线接出，在线圈前合流。触点和线圈使用最多 13 字符的单个操作数。目标空网须容纳两排图元。以下是已验的第 15 空网。

```json
{"op":"insert_coil_rung","network":15,"parallel_contacts":[
  {"operand":"M20","type":"normally_open"},
  {"operand":"M21","type":"normally_closed"}
],"coil":"M24"}
```

沿用上面的文件或编辑器命令。回执的 `network.parallel_contacts` 按上、下排列出图元，`network.join_connection` 给出实测合流连接。编辑器应用后先核对完整的两条支路和线圈，再显式保存并读回磁盘。若预检报告绘图区不足，选择有足够行高的空网。

### 文件直改三触点并联

在 V4.12.0.3 的普通 6.2 LD 程序和 LD FB 里，工程关闭后可将三个单列触点从左母线接到同一个普通线圈。目标空网需要六个原生绘图单位。按从上到下的顺序发送 `parallel_contacts`，用 `ladder-network-plan --mode file` 预检，再用计划摘要应用。回执列出三只触点、线圈及合流连接，写入后核对中间竖线记录和完整网络。

```json
{"op":"insert_coil_rung","network":15,"parallel_contacts":[{"type":"normally_open","operand":"M920"},{"type":"normally_closed","operand":"M921"},{"type":"rising_edge","operand":"M922"}],"coil":"M923"}
```

重开工程后用 `compile-run` 核对本轮编译。AutoShop 可能重分配合流与末端连接号，并仅缓存线圈所在的绘图行。Bridge 在图元、操作数和完整连接拓扑一致时记录这些编译差量。

### 编辑器三触点并联

用同一 `insert_coil_rung` 请求和 `ladder-network-plan --mode editor`。选择已打开的准确项目和干净的目标标签，提供 PID 和关工程时采集的登记基线。Bridge 核对整图及足够高的空网，添加三只触点、线圈和中间竖线，并核对合流关系及非目标逻辑。写入缓冲后可以用 `ladder-network-editor-save` 单独保存，也可以在应用时显式指定 `--save`。若 AutoShop 使 `steps.dat` 或目标的编译缓存失效，保存回执以 `native_generated_file_invalidations` 列出实际差异。重开后用 `compile-run` 核对本次编译。

整图读取和粘贴会核对并恢复剪贴板。支持已验证的纯文本及 Windows `CanIncludeInClipboardHistory` 标志。在恢复期间遇到格式或序号变化，命令停在对应阶段；先从回执确定是否派发了缓冲或保存，再核对当前状态。

### 增删已有网络的末条并联支路

`set_parallel_contacts` 用于 V4.12.0.3 的 6.2 原生 MAIN、普通 LD 和 LD FB。`expected` 和 `value` 都按从上到下列出单列触点，保留支路的类型与操作数须完全相同，每次只增加或删除最下面的一只触点。目标使用普通线圈。

一只触点扩展为两路、两路扩展为三路时，空间不足可增加两个绘图单位，并按原生布局顺移后续网络。普通 LD 和 LD FB 的内嵌 ST `EXECUTE` 连带顺移见下面的配对登记流程。交换 `expected` 和 `value` 可删除末支路，原上方触点、线圈及其连接保持。F7 可能回缩空白绘图行。

```json
{"op":"set_parallel_contacts","network":1,"coil":"M930","expected":[{"type":"normally_open","operand":"M900"}],"value":[{"type":"normally_open","operand":"M900"},{"type":"normally_closed","operand":"M904"}]}
```

两路增加为三路时，新增末触点及中间竖线。三路减到两路时，删除这两条原生图元记录。

```json
{"op":"set_parallel_contacts","network":15,"coil":"M923","expected":[{"type":"normally_open","operand":"M920"},{"type":"normally_closed","operand":"M921"}],"value":[{"type":"normally_open","operand":"M920"},{"type":"normally_closed","operand":"M921"},{"type":"rising_edge","operand":"M922"}]}
```

保存为 `changes.json` 后用 `ladder-network-plan --mode file` 或 `--mode editor` 预检。文件模式使用关闭工程，应用时带计划哈希和工程外的备份目录。编辑器模式提供 PID 和登记基线，在两步之间核对隔离触点，在完成后核对整图。先改缓冲时提供 `--buffer-receipt`，再用 `ladder-network-editor-save` 显式保存，也可在应用时直接指定 `--save`。保存回执中的 `network.join_connection` 是回读值，AutoShop 可能重新分配连接号。

移除时交换上例的 `expected` 和 `value`。每次保持准确的旧触点列表，重开并用 `compile-run` 核对当次编译。若编辑器返回 `detached_contact`，回执记录了已完成的中间阶段，先核对当前草稿和备份再继续。

在 V4.12.0.3 Easy522 的普通 LD 和 LD FB 中，若删除支路可能使后续 EXECUTE 在 F7 后上移，预检的 `network.compile_execute_relocation` 会列出受影响的引用和绘图行位移。闭态文件保存保留原始坐标。编辑器用显式 `--save`，按选中网络删除并核对落盘的完整图形。随后按[编译登记确认](capabilities.md#编译回缩后的-execute-登记确认)核对本次 F7 和关闭后的 HCP。

编译回缩后如需撤回删除，正常关闭工程，用原应用回执中的原生图备份预检 `{"op":"restore","backup":"<绝对备份路径>"}`。若子登记坐标也需恢复，预检列出 `execute_registration`，应用写入并核对图与 HCP。用本次配对恢复回执的 `backup` 同时撤回两份文件时，按下方的 `restore_execute_parallel_contacts` 流程。

#### 并联扩行时顺移 EXECUTE

V4.12.0.3 Easy522 的普通 LD 和 LD FB 若在后续含 EXECUTE 的图中增加第一条或第三条并联支路，仍沿用上面的 `set_parallel_contacts`。确有顺移时，预检的 `network.execute_registration` 列出每个原引用的新旧坐标。现有 EXECUTE 正文和引用保持，后续网络按原顺序顺移两个绘图单位。

文件模式的 `pair_verified` 表示已写入并核对目标图和 HCP。恢复时向 `ladder-network-plan` 提交 `{"op":"restore_execute_parallel_contacts","backup":"<应用回执中的绝对备份目录>"}`。当前两份原生文件的摘要须与同一个备份阶段一致。

编辑器模式调用应用时显式传 `--save`。保存回执在登记确认前为 `ladder_network_editor_registration_pending`。在已授权的正常关闭之后，使用同一次 `registration_receipt` 和摘要确认。

```powershell
python -B $bridge ladder-network-execute-confirm --receipt-file $saved.registration_receipt --expect-receipt-sha256 $saved.registration_receipt_sha256
```

确认后可重开运行 F7。涉及后续 EXECUTE 的删支路及编译回缩继续按单独布局取证，如需撤回闭态扩行可使用上述配对恢复。

### 新增 TONR 和修改引脚

V4.12.0.3 Easy522 的 6.2 梯形图支持在空网插入常开 M 触点和 TPR、TONR、TOFR 或 TACR。定时器占四列和六个原生绘图单位。空网空间不足时，按已观察的原生布局顺移后续网络。`PT` 接受 K 常数或 D 起址，`R` 与 `Q` 使用 M，`ET` 使用 D。请求显式指定 `instruction`，桥接器据此生成显示串和四个原生引脚记录。

```json
{"op":"insert_timer_rung","instruction":"TOFR","network":15,"contact":"M950","pins":{"PT":"K1000","R":"M951","Q":"M952","ET":"D610"}}
```

修改时，从梯形图读取回执取指令名、网络编号、图元 ID 和引脚的准确旧值。此操作保留另外三个引脚和接线。

```json
{"op":"set_timer_pin","instruction":"TOFR","network":15,"element_id":4301,"pin":"PT","expected":"K1000","value":"D614"}
```

原 `insert_tonr_rung` 和 `set_tonr_pin` 可按原请求格式操作 TONR。

文件模式用 `ladder-network-plan --mode file` 预检，并用计划哈希及工程外备份位置应用。编辑器模式提供 PID 和登记基线。新增时先核对触点再插入定时器，改引脚时核对块、引脚次序和当前操作数。常规图可先生成 `--buffer-receipt`，再用 `ladder-network-editor-save` 显式保存。重开后用 `compile-run` 核对本次编译，再核对显示文本、原生实际值和连接。

普通 LD 或 LD FB 新增定时器顺移后续 EXECUTE 时，预检的 `network.execute_registration` 列出引用及新旧坐标。文件模式成对写入目标图和 HCP，可用 `{"op":"restore_execute_timer","backup":"<绝对路径>"}` 从 `insert_timer_rung` 的应用回执取唯一备份成对撤回。原 `insert_tonr_rung` 使用 `restore_execute_tonr`。

编辑器预检出现 `editor_binding=selected_timer`、`selected_timer_pin`、`selected_tonr` 或 `selected_tonr_pin` 时，应用须直接传 `--save`。通过原位控件核对四个引脚，保存后回读整图和非目标文件。混合图上的这条路径核对已登记 EXECUTE 及目标网，即使视图中有已展开的内嵌 ST 控件也使用原位选择。若回执带 `registration_receipt`，正常关闭工程，再用 `ladder-network-execute-confirm --receipt-file <登记回执> --expect-receipt-sha256 <回执摘要>` 确认。若确认仍有待更新坐标，重开目标图运行 F7，再关闭检查 HCP。改引脚且登记未移动时，显式保存的回执直接报告磁盘回读结果。

### 新增数据传送、自增和算术指令

V4.12.0.3 Easy522 的 6.2 归档可用 `insert_word_rung` 在空网接入 M 触点及选定指令。默认使用常开触点，可用 `contact_type` 指定触点类型。传送 MOV、MOVP、DMOV、DMOVP 提供 `source` 和 `destination`。INC、INCP、DINC、DINCP、DEC、DDEC 提供读写 `target`。单字及双字算术 ADD、DADD、SUB、DSUB、MUL、DMUL、DIV、DDIV 提供 `left`、`right` 和 `destination`。写入目标用 D 起址，输入还可以用 K 常数。已有图元改值使用 `set_word_operand`，同时指定准确指令名、原网号、图元 ID、实参名和旧值。

```json
{"op":"insert_word_rung","instruction":"MOV","network":1,"contact":"M950","operands":{"source":"K150","destination":"D640"}}
```

```json
{"op":"set_word_operand","instruction":"INCP","network":10,"element_id":4601,"operand":"target","expected":"D648","value":"D649"}
```

算术指令请求可用一个 D 输入、一个 K 常数和一个 D 结果地址。

```json
{"op":"insert_word_rung","instruction":"DADD","network":1,"contact":"M950","operands":{"left":"D614","right":"K5","destination":"D640"}}
```

用 `ladder-network-plan` 预检，再用 `ladder-network-apply` 和计划 SHA-256 应用。空网空间不足时，按原生指令占用的四个或六个绘图单位扩行。若移动已登记 EXECUTE，文件模式配对写入图和 HCP，`{"op":"restore_execute_word","backup":"<绝对路径>"}` 可从这批应用的唯一备份还原。

编辑器使用原位操作数控件核对实际值，应用时传 `--save`，再回读整图。若回执包含登记回执，正常关闭工程后执行 `ladder-network-execute-confirm`。若确认显示旧坐标待更新，重开后用 `compile-run` 核对本次 F7，并在关闭后核对实际 HCP。编译回执将已核对的连接和行缓存变化列为 `verified_ladder_order_changes`。

### 带上下限的软件计数

`comparison` 将 LD 或 LDD 比较串在触点与字指令之间。计数步以 `rising_edge` 接入脉冲，在比较满足时执行 INC、DINC、DEC 或 DDEC。比较宽度与计数值宽度相同，比较和字指令使用同一 D 起址。

以下三个 JSON 分别保存到请求文件，给同一梯形图的三个已有空网逐项预检和应用。把复位网放在计数网之后，到值输出放在复位之后。示例从 0 向上计数，在单字上限停止，到 10 时输出 M952。

```json
{"op":"insert_word_rung","network":1,"instruction":"INC","contact":"M950","contact_type":"rising_edge","comparison":{"instruction":"LD<","left":"D720","right":"K32767"},"operands":{"target":"D720"}}
```

```json
{"op":"insert_word_rung","network":3,"instruction":"MOV","contact":"M951","operands":{"source":"K0","destination":"D720"}}
```

```json
{"op":"insert_comparison_rung","network":10,"instruction":"LD>=","left":"D720","right":"K10","coil":"M952"}
```

双字减计数可将计数步换为 DDEC 和 `LDD>` 比较 `K0`，用 DMOV 复位到所需起始值，完成条件用 `LDD<=` 比较 `K0`。为计数值留出连续两个 D 寄存器。编辑器逐项使用 `--save`，文件模式逐项使用本次计划哈希和唯一备份。确认一项落盘和登记协调后再预检下一项。

### 新增比较触点和改操作数

V4.12.0.3 Easy522 的 6.2 梯形图支持 `LD=`、`LD<>`、`LD<`、`LD>`、`LD<=`、`LD>=` 及对应的 `LDD` 形式。比较输入可用 D 区起址或十进制 K 常数，K 常数允许负值。输出接普通 M 线圈。需要扩展空网时，按已观察的行位置顺移后续网络。MAIN 已编译的行缓存和 AutoShop 一样保留到下次 F7。普通 LD 和 LD FB 新增比较网若移动后续 EXECUTE，预检在 `network.execute_registration` 列出已有引用和新旧坐标。

文件模式按同一计划成对写入图形和 HCP。撤回时使用应用回执的备份路径预检 `{"op":"restore_execute_comparison","backup":"<绝对路径>"}`。恢复要求图形和 HCP 同时匹配备份记录的同一阶段。

编辑器若回显 `editor_binding=selected_comparison`，应用时直接传 `--save`。保存后正常关闭工程，再用 `ladder-network-execute-confirm` 和同次登记回执的摘要作只读确认。回执若列出 `registration.existing_coordinates_pending`，表示 AutoShop 仍保存了已核对的旧坐标。重开目标图运行本次 F7，再关闭查看最终 HCP 登记。

```json
{"op":"insert_comparison_rung","network":2,"instruction":"LD>=","left":"D614","right":"K1000","coil":"M930"}
```

```json
{"op":"set_comparison_operand","network":2,"element_id":400,"operand":"right","expected":"K1000","value":"D616"}
```

分别保存请求，使用 `ladder-network-plan` 的 `file` 或 `editor` 模式。第二份请求的 `element_id` 和旧值取自新一次回读。用计划哈希和唯一备份位置应用。已有全图缓冲读取能力的图可用 `--buffer-receipt` 配合 `ladder-network-editor-save`。

含 EXECUTE 的图若回显 `editor_binding=selected_comparison_operand`，用显式 `--save`。编辑器用原位控件核对比较块的两个旧输入，修改指定输入并核对两个新值。磁盘回读核对完整图形、其他源文件和 EXECUTE 坐标。此流程无需复制图形到剪贴板。关闭并重开后用 `compile-run` 取得本次诊断。

### 在已有网络中插入串联比较

`insert_series_comparison` 用于 V4.12.0.3 Easy522 的 MAIN、普通 LD 和 LD FB。选中至少一只前置触点之后的图元，提供该图元的 ID 和当前显示文本。目标网络是从左母线到普通线圈的单行串联，原触点和线圈顺序保持。文件模式要求目标工程关闭。编辑器模式先核对新增横线，再在同一位置插入串联比较，单独验证缓冲与显式保存。

```json
{"op":"insert_series_comparison","network":1,"element_id":101,"expected":"M930","instruction":"LDD<>","left":"D614","right":"K1000"}
```

比较占四列和六个绘图单位。绘图行不足时，CLI 会移动符合布局的后续网并核对连接。有后续 EXECUTE 发生顺移时，文件模式配对更新目标图与 HCP。撤回这次配对插入用 `{"op":"restore_execute_series_comparison","backup":"<应用回执中的绝对目录>"}`。编辑器预检返回 `editor_binding=selected_series_comparison` 时，应用传 `--save`，正常关闭后用 `ladder-network-execute-confirm` 确认。仍待 F7 更新的坐标可在重开编译后复核。预检及应用使用本页的 `ladder-network-plan` 和 `ladder-network-apply`。通过 `--buffer-receipt` 保留编辑器缓冲回执，再用 `ladder-network-editor-save` 持久保存。保存或 F7 后可重新读取原图元、比较及后接图元的实际连接。

### 在已有网络中插入普通触点

V4.12.0.3 Easy522 的 MAIN、普通 LD 和 LD FB 使用 `insert_series_contact`。在已有单行串联网中，以右侧原图元的 ID 和显示文本定位，可在线圈前、已有触点之间或首列插入。新首触点接左母线，原触点和线圈以原相对顺序右移。

```json
{"op":"insert_series_contact","network":1,"element_id":101,"expected":"M930","type":"rising_edge","operand":"M904"}
```

`type` 可使用 `normally_open`、`normally_closed`、`rising_edge` 或 `falling_edge`。在单列布局中，操作数是最多 13 个字符的设备名、变量名或单级结构成员。LD FB 的常开和常闭触点另支持 14 到 30 字符的双列布局。

文件模式在工程关闭后预检和写入。编辑器模式先核对原位置并回读单格横线，再写入触点并核对整图。用 `--buffer-receipt` 取得缓冲回执，随后用 `ladder-network-editor-save` 显式保存。F7 回执会核对已观察的双列接点重分配。含 EXECUTE 的图使用文件模式。

### 删除已有串联触点

V4.12.0.3 Easy522 的 MAIN、普通 LD 和 LD FB 可按原网号、图元 ID 和旧显示文本删除一只常开、常闭、边沿或比较触点。回路须是从母线到普通线圈的单行串联，删除后须保留至少一个条件。删除首只触点时，下一只触点接回左母线。删除中间触点时，原前后图元重新相连。原线圈保留，右侧图元左移。

```json
{"op":"delete_series_contact","network":1,"element_id":101,"expected":"LD>= D614 K1000"}
```

两种模式均用 `ladder-network-plan` 和 `ladder-network-apply` 预检并应用。编辑器先核对选中图元，通过 `--buffer-receipt` 检查缓冲，再用 `ladder-network-editor-save` 显式保存。删除串联网中最后一个比较触点，若 F7 将移动后续 EXECUTE，预检列出 `network.compile_execute_relocation`。此布局的编辑器应用需显式传 `--save`。F7 返回 `compile_registration_pending` 时，正常关闭工程后用 `compile-run-confirm` 核对回缩原生图与 HCP。需恢复本次删除时，用原应用回执的原生备份预检 `{"op":"restore","backup":"<绝对路径>"}`。若图形已回缩，应用回执将验证配对恢复。删除一个网中最后一只高比较块时，文件直改与 AutoShop 保存一样保留原绘图行，`compile-run` 可以核对 F7 后已观察的后续网统一上移、连接编号和缓存回写。

### 在并联合流后增删公共串联触点

V4.12.0.3 Easy522 的 6.2 档案支持两只或三只并联触点合流后接普通线圈的网络。在线圈前插入一只单列常开或常闭触点时，用线圈的原始图元 ID 和显示文本定位。示例中的 `M908` 对合流后的所有支路生效。

```json
{"op":"insert_series_contact","network":1,"element_id":101,"expected":"M930","type":"normally_open","operand":"M908"}
```

删除时先读取公共触点的实际图元 ID 与显示文本。删除后全部支路重新直接驱动原线圈。

```json
{"op":"delete_series_contact","network":1,"element_id":101,"expected":"M908"}
```

通过 `ladder-network-plan` 核对 `network.series.parallel_branch_ids` 中的支路和 `following_id` 指向的线圈，再用 `ladder-network-apply` 和计划 SHA-256 应用。编辑器操作需要 `--save`。保存后回读核对整图及后续 EXECUTE 登记。F7 回执会核对已经观察的编译连接编号与行缓存变化。

### 在单条并联支路内增删触点

在 V4.12.0.3 Easy522 的普通 LD 或 LD FB 中，可在两路或三路并联的普通线圈网络里，选定一条只有一个触点的支路，串入单列常开或常闭触点。用该支路原触点的 ID 和显示文本定位。其他支路用横线维持原有条件。

```json
{"op":"insert_series_contact","network":1,"element_id":300,"expected":"M904","type":"normally_open","operand":"M912"}
```

删除时读取要移除的触点及其当前图元 ID。该支路的另一只触点保留。先保存成横线，在下次 F7 按原生规则缩回列宽。

```json
{"op":"delete_series_contact","network":1,"element_id":300,"expected":"M912"}
```

文件模式在工程关闭后使用 `ladder-network-plan` 和 `ladder-network-apply`。编辑器模式须传 `--save`。预检列出 `network.series.branch_inlets`，回读核对原支路、线圈、其他网络及后续 EXECUTE。F7 可能把其他支路的横线移到触点后面，一并核对实际导通关系。

### 置位和复位线圈

V4.12.0.3 Easy522 的普通 LD 子程序和 LD FB 支持闭态写入与编辑器缓冲、显式保存。`insert_coil_rung` 增加可选 `coil_type`。默认普通线圈，`set` 对应 SET，`reset` 对应 RST。置位和复位可接单只或串联触点，原生线圈占两列。写入前核对目标空网，保存后核对实际指令、操作数和端点。以下两项分别建立计划，可用另一个触点控制同一个操作数。

```json
{"op":"insert_coil_rung","network":2,"contact":"M20","coil":"M90","coil_type":"set"}
```

```json
{"op":"insert_coil_rung","network":3,"contact":"M21","coil":"M90","coil_type":"reset"}
```

原位换操作数用 `set_operand`，填读取到的 `element_id`。`expected` 与 `value` 只包含操作数。`kind` 用 `set_coil` 或 `reset_coil`，工具核对原生 `SET`／`RST` 字样和宽度，保留位置及连接。以下示例的 ID 来自对应图元回读。

```json
{"op":"set_operand","network":2,"element_id":401,"kind":"set_coil","expected":"M90","value":"M91"}
```

每次用新基线运行本页的 `ladder-network-plan`、`ladder-network-apply`。编辑器再用 `ladder-network-editor-save` 后核对磁盘。SET／RST 操作数最多 13 字符，已验空网单触点置位／复位及已有线圈原位换操作数。`parallel_contacts` 继续适用于普通线圈。

### 上升沿和下降沿触点

V4.12.0.3 Easy522 的普通 LD 子程序和 LD FB 支持单列边沿触点。`rising_edge` 为 LDP，`falling_edge` 为 LDF，操作数使用最多 13 字符的单个符号或结构成员。空网可用 `contacts` 串联，或用 `parallel_contacts` 上下并联后接普通线圈。以下两个动作各自建立计划。

```json
{"op":"insert_coil_rung","network":2,"contacts":[{"type":"rising_edge","operand":"M20"},{"type":"falling_edge","operand":"M21"}],"coil":"M90"}
```

```json
{"op":"insert_coil_rung","network":15,"parallel_contacts":[{"type":"rising_edge","operand":"M24"},{"type":"falling_edge","operand":"M25"}],"coil":"M91"}
```

已有图元用 `set_operand` 改操作数，或用 `set_contact` 切换类型。输入完整原类型、操作数、网号与真实图元 ID，两种操作均核对原接线。

```json
{"op":"set_operand","network":2,"element_id":400,"kind":"rising_edge","expected":"M20","value":"M26"}
```

```json
{"op":"set_contact","network":15,"element_id":4300,"operand":"M24","expected":"rising_edge","value":"falling_edge"}
```

文件直改先关闭工程。编辑器先核对缓冲，再显式保存并完整回读。已验边沿串联和并联接普通线圈、原位改两类边沿操作数，以及在并联中切换两个边沿方向。组合 SET／RST、其他布局及更多分支另行核对。

## 编辑器操作

先在关闭工程时为当前 AutoShop 进程捕获[工程登记基线](project-registration.md)。随后正常打开同一路径的工程，将目标梯形图标签打开并置为活动标签。保持窗口可见、画布有足够空间，关闭对话框并完成所有单元格编辑。预检需要干净标签和本进程的登记基线，会临时选择全图并恢复支持的剪贴板内容。

```powershell
python -B $bridge project-registration-capture --project "$hcp" --pid $pidValue --output "$registration"
python -B $bridge ladder-network-plan --mode editor --project "$hcp" --program SingleAxisCtrl --changes "$request" --pid $pidValue --registration-baseline "$registration" --output "$plan"
python -B $bridge ladder-network-apply --plan-file "$plan" --expect-plan-sha256 "$planHash" --backup-root "$backups" --buffer-receipt "$buffer" --experimental
python -B $bridge ladder-network-editor-save --receipt-file "$buffer" --expect-receipt-sha256 "$bufferHash" --experimental
```

`ladder_network_buffer_verified` 表示已回读未保存的网络、触点和块，磁盘哈希保持。把返回的 `buffer_receipt_sha256` 用作 `$bufferHash`，保持工程、标签和缓冲不变，显式保存。`ladder_network_editor_saved_verified` 表示已核对窗口和磁盘中的网络、原有图元和连接、FB 声明及非目标文件。AutoShop 加载时可能调整图元行坐标、已观察的块高度和连接 ID，校验按网络、图元顺序、字段和连接端点核对这些记录。若同一次调用已明确授权保存，也可以在 `ladder-network-apply` 使用 `--save`。

## 结果核对

用[梯形图读取脚本](ladder-reading.md)读取返回的网络序号和完整的连接、引脚。两种模式的 CLI 都不会主动打开或关闭工程、自动编译、执行 PLC 操作。内嵌 ST 的整图编辑、复杂分支和排序仍按各自支持范围处理。

失败时查看 `phase`、`error`、`backup`、`last_verified_buffer_stage`、`save_dispatched`、`observed_native_sha256` 和 `disk_content_changed`。目标窗口缺失、标签未定位、缓冲写入失败和保存后回读失败具有不同的阶段或错误码。出现 `partial` 时保留窗口与备份，先按实际缓冲和磁盘内容核对，避免重复应用。
