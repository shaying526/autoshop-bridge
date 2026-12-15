# 能力和证据边界

## 模板配置

仅用于关闭的 V4.12.0.3 Easy522 直接 HCP，事先核对用户指定的目标、参数和授权。先以 `modbus-rtu-read --project P` 或 `axis-settings-read --project P` 读实际配置。相同前缀的 `-plan --project P --changes C --output PLAN` 输出前后值与摘要，核对后 `-apply --plan-file PLAN --expect-plan-sha256 HASH --backup-root OUT --experimental`。C、PLAN、OUT 放在工程外，每次更改后重新读取并生成下一份计划。下列 JSON 各自独立，仅演示离线副本。

- COM0 RS485 未启用 8N2 或已启用 RTU 主站切至 9600 8N1 用 `{"schema":1,"mode":"rtu_master_8n1","baud":9600}`。已启用时可仅改 baud。
- 首行或增行用 `{"schema":1,"changes":[{"add":{"name":"slave","station":1,"function_code":4,"remote_start":0,"length":2,"local_start":"D200","cycle_ms":30,"retries":1}}]}`。改行用 `{"schema":1,"changes":[{"row":1,"expect_record_sha256":"读取到的行摘要","set":{"cycle_ms":31}}]}`。按原始起址填写，不自动推算寄存器编号。
- 毫米直线轴用 `{"schema":1,"axis":"Axis_0小Y1","set":{"gear_enabled":true,"gear_numerator":2,"gear_denominator":3,"travel_per_rev":9}}`。切换变速装置必须给出有效行程。另支持 pulses_per_rev（十进制）、max_speed、jog_speed、max_acceleration、negative_limit、positive_limit。保留限位开关状态。station_reference_raw 是模板原始引用，不推断物理站号，不改绑定。仅识别数据与临时镜像一致、站记录和启动项可交叉验证的布局。
- 写后重读，再用 AutoShop 打开隔离副本核对界面、离线 F7。若 compile_result_uncertain，按 follow_up 核对变化后重新建立基线复验。编译不证明实机通信、运动效果或机械参数正确。

## 运动控制与轴引用

使用 axis-read --project 工程.hcp 列出已识别的 EtherCAT 轴记录。加 --consumer MAIN.LD 逐网核对直接 MC Axis 输入的精确名称。未匹配也可能使用间接引用。未确认从站绑定、机械参数和运行状态。普通 LD 闭态新增 MC_Power、MC_ReadActualPosition、MC_MoveAbsolute 见[梯形图写入](ladder-writing.md)。


## 从正文选区查引用

`--snapshot-file` 接收一次 `editor-read --draft` 的快照，仅覆盖这一份 ST、LiteST FB 或 FC 正文。声明与磁盘须匹配，其他来源仍按磁盘读取。已有符号可传 `--symbol`。从同一编辑器的光标或选区出发时用 `--position-file` 和位置回执哈希替代符号。工程打开时附原登记基线及 PID，先核对工程和会话。查询不自动刷新快照。

```powershell
python -B $bridge code-query --project $hcp --snapshot-file $draft --position-file $position --expect-position-sha256 $positionSha --project-registration-baseline $registration --pid $pidValue --relation accesses --cross-language
```

`--cross-language` 可用于 references、accesses、reads、writes 或 callers。复核 `location_counts`、`ladder_files_skipped` 和未解析方向。间接运行时绑定不据此认定。

## 跨工程通信变量反查

```powershell
python -B $bridge modbus-tcp-find --project $sourceHcp --project $targetHcp --name Ready --name BatchCount
```

仅查询列出的工程，按 GVT 根名忽略大小写精确匹配。同名对象按工程路径、登记和表哈希分别核对。映射的 `direction` 表示远端读写，`local_access` 表示本地读写，触发或使能属于控制读取。检查未解析操作数、未匹配名称和每个工程结果。部分失败时只使用已成功的结果。

## 映射覆盖与轮询估算

```powershell
python -B $bridge modbus-tcp-usage --project $hcp
python -B $bridge modbus-tcp-estimate --project $hcp --response-ms 10
python -B $bridge modbus-tcp-estimate --project $hcp --response-ms 10 --cycle-ms 100 --retries 0
```

工程关闭后，`modbus-tcp-usage` 按 GVT 根列出映射、触发和使能引用，以及地址范围重合。先检查 `unresolved_operands`、`unavailable_tables` 和编译分配表的时效。未映射候选仍可能用于其他协议和程序，不能据此删除。

`modbus-tcp-estimate` 按 IP、端口及站号估算串行处理需求。响应时间由调用方给出，可统一覆盖周期和重试次数。首试成功、最后一次重试成功、全部超时分别计算。需求超过 100% 表示该假设下单个串行处理单元无法按给定周期完成。响应时间达到超时值时不提供成功估计。复核排除项和使能假设。无在线测量。

## 工程依赖诊断

按声明来源、方向、名称和原始初值过滤时，先查工程内类型。可指定 `--type-source project|system|library|builtin|all`，`--pin-direction IN|OUT|INOUT|VAR|MEMBER`。名称按不区分大小写的全名过滤，初值按原始文本精确比较。未解码的库接口和没有初值字段的 FC 不能推定为空初值。每页 1 至 200 项，偏移从零开始。

```powershell
python -B $bridge project-dependencies-read --project $project --type-source project --pin-direction OUT --pin-name stateCode --default-raw 7 --type-limit 20 --type-offset 0
```

工程保存并关闭后，可指定本机 AutoShop 的 ESI、库和系统定义目录。命令直接读取 HCP 并记录各来源文件的 SHA-256。目录按真实安装位置传入。每个 `--type-name` 查询一个名称。

```powershell
python -B $bridge project-dependencies-read --project $project --esi-dir $xmlDir --library-dir $sysLibDir --expect-library TRIG=1.0 --system-definitions-dir $xmlDir --type-name _sMCAXIS_INFO --type-name TRIG.R_TRIG --pdo 6061:00
```

- `ethercat.stations` 用厂商号、产品码和修订号对照 ESI 内容，回显原生位置、精确匹配、其他修订、缺项或冲突。目录中有识别失败的 ESI 且找不到精确项时，报告目录证据不完整。
- `generated_pdo` 按 `--pdo` 核对已识别的轴、TxPDO 和生成变量表。只有已有映射证据显示生成量缺失或描述不符时报告相应不一致。
- `libraries` 分别回显工程内登记的 `.flib`、各 `.libtemp` 与提供目录里的 `.fe` 候选。`--expect-library` 对比调用者提供版本与包文件名，工程库引用的原生版本及 AutoShop 的实际加载由工程重开及编译确认。
- `type_sources` 显示工程声明、厂商 XML、库导出和标准类型。来源重名时返回候选。对来源不可读取的项目，回执保留对应登记和错误。

若界面仍提示缺少设备 XML，可用此回执核对目标从站及实际文件，再按 AutoShop 的设备配置流程确认。诊断命令只读。

## EtherCAT PDO 查询

保存关闭工程后，按轴名、索引和子索引读取已登记的 `EtherCat.dat` 及 `SYS_ETHERCAT.ecgvt`。可给 `--consumer` 指定已登记 LD，返回该生成变量在内嵌 ST 中的直接赋值位置。`--axis` 可重复，结果分别显示 PDO 类型、生成变量类型和地址。

```powershell
python -B $bridge ethercat-pdo-read --project $project --axis 'Axis_3小Z1' --axis 'Axis_4小Z2' --axis 'Axis_5小Z3' --pdo '6061:00' --consumer 'SBR_001.LD'
```

已在 V4.12.0.3 的独立三工位工程核对三条小 Z 的 6061:00。`verified_axis_txpdo_and_variable` 指轴项、TxPDO 和生成记录均已核对。条目未观察到、重复、尚未分配或缺少生成记录有各自的状态。`esi_status=not_checked` 表示此查询未验证本机 ESI。只读查询不会触发编译或在线连接。

## 编辑器对象创建

V4.12.0.3 的 `object-plan` 支持 `litest-st`、`ld-subprogram`、`litest-fb`、`ld-fb`、`litest-fc`、`structure` 和 `gvt`。普通子程序的 `--name` 为后缀，AutoShop 写出 `SBR_` 名称。LiteST 子程序和 FB 需要非空 UTF-8 正文。LiteST FC 用完整名称，正文可选，初始声明表为空。普通 LD 与 LD FB 均创建 15 个默认空网络。LD FB 使用完整名称，初始声明表为空。结构体使用 `--members-file` 的 JSON 列表，成员字段为 `name`、`data_type` 和 `comment`。`gvt` 使用完整表名创建空表。[命名变量表](data-editing.md#新建命名全局变量表)

准备已读取的[项目登记基线](project-registration.md)，正常打开同一工程，再使用下列计划。工程保持打开且无脏编辑、活动单元格或模态提示。路径及 PID 取当前任务的真实值，每次创建使用新计划文件。

```powershell
python -B $bridge object-plan --project $project --kind litest-st --name DemoRoutine --source-file "$artifacts/routine.st" --pid $pidValue --project-registration-baseline "$artifacts/registration.json" --save-project --output "$artifacts/new-object.json"
python -B $bridge object-create --plan-file "$artifacts/new-object.json" --backup-root "$artifacts/backups" --experimental
```

```powershell
python -B $bridge object-plan --project $project --kind ld-subprogram --name DemoLD --pid $pidValue --project-registration-baseline "$artifacts/registration.json" --save-project --output "$artifacts/new-ld.json"
python -B $bridge object-create --plan-file "$artifacts/new-ld.json" --backup-root "$artifacts/backups" --experimental
```

```powershell
python -B $bridge object-plan --project $project --kind ld-fb --name FB_DemoLadder --pid $pidValue --project-registration-baseline "$artifacts/registration.json" --save-project --output "$artifacts/new-ld-fb.json"
python -B $bridge object-create --plan-file "$artifacts/new-ld-fb.json" --backup-root "$artifacts/backups" --experimental
```

```powershell
python -B $bridge object-plan --project $project --kind litest-fc --name FC_BridgeAdd --pid $pidValue --project-registration-baseline "$artifacts/registration.json" --save-project --output "$artifacts/new-fc.json"
python -B $bridge object-create --plan-file "$artifacts/new-fc.json" --backup-root "$artifacts/backups" --experimental
```

LD 回执的 `editor_tab_verified` 表示已确认新建且洁净的活动 LD 画布。空白图来自完整原生回读。`save_evidence` 分别标记对象和工程保存命令已经返回，直接 HCP 以关闭后复查为准。LD FB 的 `folder_entry_present` 报告目录记录当前是否持久化。

使用 `--save-project` 时，项目保存会在新对象自身保存后显式执行。若返回 `object_created_pending_registration`，按任务授权正常关闭工程，以直接 HCP 和重新打开的工程树核对登记。已保存的新对象无需再创建。若状态带有部分写入或对话框变化，先核对实际窗口和备份。旧版普通 ST 仍保留从手动打开的对话框使用 `object-dialog` / `object-create-st` 的路径。

## 全部编译与诊断取证

`compile-run` 在 AutoShop V4.12.0.3 的 Windows 交互会话中派发一次「全部编译」。使用该工程保存并关闭时捕获的[直接 HCP 登记基线](project-registration.md)。正常重开同一工程，保持源码和窗口不变，使用实际 PID 和工程外的新输出目录。编译依赖 AutoShop 自身的控件和编译器。

如果绑定的 AutoShop 主窗口最小化，Bridge 会在编译前恢复该窗口，并重新核对工程、进程和未保存内容。`window_preparation` 记录恢复尝试与取证前的窗口状态。窗口仍不可见或身份改变时，预检停止。如果窗口在派发后被最小化，回执保留本次派发并返回取证不确定。

```powershell
python -B $bridge compile-run --project $project --pid $pidValue --registration-file "$artifacts/registration.json" --output "$artifacts/compile-01" --timeout 60 --experimental
```

输出目录保存 `input.json`、唯一备份、派发记录、编译窗口前后截图和 `result.json`。结果包含派发和读回时间、源码差异、已登记非源码差异及本轮原生诊断。已观察的中文编译面板可返回完成时间 `completed_at` 和 `whole_project_error_count`。同字节 `.rst` 在本轮确实重写且面板完成已确认时，会回传原文及刷新依据。生成 ST 行列与原编辑器源码位置各有自己的范围。

已确认失败的编译可返回 `compile_pane_errors`。其中 `text` 是逐字形与本次画面核对的完整错误行，保留面板行号及截图 SHA-256。已用登记核对的对象可附 `registered_object`、`pane_line` 和 `pane_column`。`compile_pane_error_text_complete` 为 `true` 表示本轮可读错误行与已确认总错误数一致。字形存在多种解释时，用原生 `.rst` 或登记证据消除歧义。已确认的源码位置也见 `diagnostic_source_locations`。

`whole_project_warning_count` 统计从本轮开始标记到统计行之间的警告行，同文重复出现按行计数。完整核对且没有警告时为 `0`，覆盖不足、存在无法识别的行或读回不一致时为 `null`。`compile_pane_warnings` 提供逐字形核对的原文、登记对象、原面板行列及截图摘要。`compile_pane_warning_text_complete` 表示每条警告都恢复了全文。已用原生普通 LD 或 LD FB 的目标线圈消除字形歧义时，`source_location` 附文件、网络号、图元和原生哈希，可用于下方跳转。

编译输出短暂刷新或滚动位置失效时，CLI 在原命令的超时范围内继续读回。日志底部已完全可见时直接采集。若发生暂态中断，成功回执的编译后截图条目会记录 `transient_reads` 和 `last_transient_error`。截图仍须和本次派发、稳定输出及工程源码校验共同核对。

已登记的 6.2 梯形图在编译期间可能重排原生图元和映射记录。`source_file_deltas` 仍报告原文件哈希变化。只有从本次备份到实际读回的完整原生比较能证明变化局限于这两类记录的存储顺序，且工程复核通过，才记录到 `verified_ladder_order_changes`。网络顺序、图元字节、连接、声明、内嵌正文或容器有变化时，源码差异继续触发不确定状态。

在 V4.12.0.3 Easy522 首次分配后，`verified_gvt_allocation_changes` 单列已证明的原生地址 DWORD 变化，附每个变量的旧值、新值、位长、软元件地址、本次 `VarNameAndAddr.csv` 摘要及编译前备份。回执仍保留全部 `source_file_deltas`。其它 GVT 字节不同、地址清单过期或记录不唯一时，保留原来的不确定结果。AutoShop 派发后若在同一输出窗切换到新的列表，工具重新发现唯一可见列表，再核对本次稳定输出与编译时间。`panes` 中的 `list_rebindings` 返回重定位次数。

当 AutoShop 的地址清单在完成面板所示秒之后落盘，`late_address_list_evidence` 表示 Bridge 已用本次刷新的一组程序产物、相同的变量代际及完整原生分配记录交叉确认。清单须在程序产物写入后 1 秒内更新，且在本次稳定观测中已读到变化。完成面板、错误数及原生诊断仍按原有时间条件核对。

首次回写覆盖绑定 D 区的一维全局 `INT`／`DINT`／`REAL` 数组，以及绑定 M 区的一维全局 `BOOL` 数组。数组必须从待分配状态取得本次地址，GVT 原生数组长度、总位宽和设备区间必须与本次编译结果一致。可在 `verified_gvt_allocation_changes` 中核对四字节地址差异和完整数组位长。

切换掉电保持属性后，已分配但未绑设备的变量可在首次 F7 时迁移到对应分配区。实测覆盖 `INT` 标量、`BOOL[9]`、`INT[5]`、`REAL[2,3]`、扁平 INT 结构，以及含 `INT[4]` 和 `BOOL` 成员的结构。数组位长来自原生维数和元素宽度。结构位长来自本次编译前后哈希相同的已登记 STRU。确认新旧区域、对齐、完整字节差异及本次地址清单后，回执使用 `retention_area_reallocation: true` 标记。

Easy522 的组合编译还可报告 `verified_fbi_allocation_changes`。覆盖已观察的新增实例首次分配和既有实例在同一地址区内的重分配。旗标、原生地址和本次地址表须逐项一致，其他 FBI 字节须保持。`verified_ladder_order_changes` 可记录 MAIN、普通 LD 和 LD 型 FB 的连接编号映射。独立 LD 的新活动行缓存须与全部实际执行图元的行集合一致。回执用 `added_active_rows`、`removed_active_rows` 报告刷新前后的行差异。引脚、连接端点、声明、正文和其他原生字段仍逐项核对。

`verified_fci_allocation_changes` 可报告空表首次生成的 FC 实例、已有表新增的实例以及已登记实例的地址重分配。新增时逐字节核对原记录及相对顺序，地址重分配时只允许地址字段变化。Bridge 逐条核对 HCP 登记、实际 FCI 和本次生成的 `VarNameAndAddr.csv`，在回执中列出地址和本次位长。未知记录变化继续返回 `compile_result_uncertain`。

`verified_registered_compile_metadata` 记录匹配本次 `userprog.prg` 与 `varsinfo.foid` 的 `varid.vid` 标识。回执保留 `source_file_deltas`、`registered_non_source_deltas` 和备份路径。未能解释的项目文件变化返回 `compile_result_uncertain`，可从 `unverified_compile_file_deltas` 查看对应文件。

### 从正文保存回执继续编译

`editor-save-apply` 或 `editor-save-resume` 成功后，保持同一工程、进程和保存过的原标签打开。在整个会话干净时，把原批准计划、计划摘要和完整完成回执交给编译。`input.json` 和结果中的 `saved_compile_input` 记录保存结果的文件摘要和本次采用的原生哈希。仍需原闭态登记基线。

```powershell
$savedResult = "$artifacts/save-result/result.json"
$saveHash = (Get-FileHash -LiteralPath $savedResult -Algorithm SHA256).Hash.ToLowerInvariant()
python -B $bridge compile-run --project $project --pid $pidValue --registration-file "$artifacts/registration.json" --save-plan "$artifacts/save-plan.json" --expect-save-plan-sha256 $planHash --save-result $savedResult --expect-save-result-sha256 $saveHash --output "$artifacts/compile-after-save" --experimental
```

`$planHash` 使用批准保存计划时的 `plan_sha256`。保存和编译各自显式执行。未保存缓冲、部分保存、改过的原生文件或回执会在派发前被拒绝。单个目标也可通过 `editor-save-plan` 生成相同的输入链。

### 编译返回码

| 退出码 | 含义 |
| --- | --- |
| 0 | `compile_succeeded`，已确认本次完成，面板统计为 0 错误，源码基线一致 |
| 2 | `compile_failed` 表示本轮面板确认失败。 `compile_native_error_observed` 表示已观察到新的原生错误，整工程统计仍待核对 |
| 3 | `compile_visual_review_required`，查看最后几张截图中的时间及统计 |
| 1 | 预检失败、`compile_result_uncertain` 或 `compile_registration_pending`。查看阶段和派发情况。登记待确认时复用本次回执 |

#### 编译回缩后的 EXECUTE 登记确认

在已验普通 LD 或 LD FB 删减末支路后，AutoShop 可能在 F7 回缩两行，并同步移动后续 EXECUTE。Bridge 核对本次编译面板和重建后的完整原生图形，返回 `compile_registration_pending`，列出每个移动的引用。保持同一编译的源码和工程文件，正常关闭工程，再用原始回执完成只读确认。

```powershell
$compileResult = "$artifacts/compile-01/result.json"
$compileDigest = (Get-FileHash -LiteralPath $compileResult -Algorithm SHA256).Hash.ToLowerInvariant()
python -B $bridge compile-run-confirm --result-file $compileResult --expect-result-sha256 $compileDigest
```

确认返回 `compile_succeeded` 和 `registration_verified` 时，图形及关闭后落盘的 HCP 子登记均已核对。HCP 占用、来源变化或登记不符时先核对当前状态和编译证据。

软件版本、字体或布局不受支持时，保留现有原生证据及截图。编译以已保存的清洁工程为输入。通过、故意语法失败、相同错误重复出现和恢复后通过均已实测。

变量地址分配阶段提前停止时，完整面板和统计可确认 `compile_failed`，`failed_phase` 为 `variable_address_allocation`。`pane_summary` 保留开始及阶段开始时间，`completed_at` 为空。已验 GVT 缺失类型及非掉电保持区容量超限。当原生声明和面板消息逐项匹配时，回执附 `kind=declaration`、`declaration`、`declaration_ordinal`、`declared_type` 和 `native_sha256`。

面板只显示编译开始和变量地址分配开始时，Bridge 持续检查原会话直到出现进一步证据或到达 `--timeout`。若最终仍只有该阶段，回执提供 `last_observed_compile_phase`、时间和截图摘要。错误数、警告数及完成状态保留待确认。容量失败时，已核对无接线或行缓存差异的 MAIN 原生连接号调整可单独确认。

### 从编译回执定位

使用 `result.json` 中的 `diagnostic_source_locations`。`program_body` 使用正文 `line` 和 `source_sha256`，`ladder_element` 和 `embedded_st` 使用 `network` 和 `native_sha256`。`declaration` 用 `program`、完整声明名与 `native_sha256`。内嵌正文的 `line` 同时保留，进入该 EXECUTE 后可查看对应行。使用同一工程登记基线。

```powershell
python -B $bridge editor-goto --project $project --pid $pidValue --program $program --project-registration-baseline "$artifacts/registration.json" --open --line 12 --expect-source-sha256 $sourceHash
python -B $bridge editor-goto --project $project --pid $pidValue --program $program --project-registration-baseline "$artifacts/registration.json" --open --network 1 --expect-native-sha256 $nativeHash
python -B $bridge editor-goto --project $project --pid $pidValue --program $program --project-registration-baseline "$artifacts/registration.json" --open --declaration $declaration --expect-native-sha256 $nativeHash
```

将示例的 12 或 1 替换为回执中的实际行号或网络号。编译器可能把 FC 的错误写入调用方的原生报告，目标程序和正文行以已核对的源位置为准。单个 LiteST FB 的错误也可能关联多条原生诊断。

`native_diagnostic_indices` 是对应 `diagnostics` 中原生报告的零起始索引。独立 LD 未定义操作数及 GVT 缺失类型可来自编译面板，原生索引为空。前者按图元和网络定位，后者按声明名定位。双线圈输出警告用 `compile_pane_warnings[].source_location` 中的 `network` 和 `native_sha256`。若打开文档后 AutoShop 改写原生文件，重新核对文件并捕获编译基线再定位。

## 文件直改删除梯形图 FB 网络

关闭工程后，可用 `ladder-network-plan` 和 `ladder-network-apply` 按原始编号删除符合布局的单个或连续空网络、仅注释网络。支持已观察的 V4.12.0.3 归档及旧布局。见[梯形图写入](ladder-writing.md)。

## 关闭工程创建 LiteST FB

使用 `offline-fb-plan` 和 `offline-fb-create` 创建空白 FB 或带一行注释的 FB。适用 AutoShop V4.11.0.5 和 V4.12.0.3 已观察的 LiteST 原生格式、直接 HCP 与平面 FB 根目录。创建后可用既有 `offline-*` 追加声明和正文。GVT 普通结构根可引用含 ARRAY 成员的已登记结构，使用 `initial_value:null`。见[离线编辑](offline-editing.md)。

## s33历史本地修订：FBI初值分页与显式成员路径

本地修订`2026-11-02.s33 / CLI1.03`：开发CLI支持工具箱初值完整稀疏分页、显式结构／FB祖先路径展开与限定标量叶编辑；公共service35签名及包外90案例保持，物理选择为显式opt-in。请求与边界见[数据编辑](data-editing.md)，实际阶段范围见[验证说明](validation.md)。最终软件与ZIP结果以包外真实回执为准；仅本地，不安装或远端发布。

## s32历史本地修订：FC已有类别与数值标量类型

本地修订`2026-11-01.s32 / CLI1.03`。FC已有声明可明确修改`category`或`data_type`：输入记录原生类型CString须为空，类型限BOOL／INT／DINT／REAL，原类别须已识别；新类别限VAR／IN／OUT／INOUT，新类型限上述四种。正常界面独立对照仅VAR→OUT、INT→REAL，其余组合仅合成检查。

文件与编辑器两模式的保存、跨会话完整六列／正文／原生回读已完成；组合编译于`2026-11-01 21:57:37`、恢复编译于`2026-11-01 22:13:13`各显示0错误／9588行。最终67份原件、独立59份源码及192文件集合和全部SHA均精确恢复，关闭观察与严格停止分别留证。FBI嵌套路径仅布局观察，尚未实现。

完整软件测试及ZIP最终结果只由随后包外真实回执提供；本段不预填测试总数、包数量或构建结论。不安装、不远端发布。请求与限制见[数据编辑](data-editing.md)，阶段范围见[验证说明](validation.md)。

## s31历史本地修订：FC普通结构与FB结构ARRAY递归默认

拟议修订`2026-11-01.s31 / CLI1.03`。本轮限定原生验收、完整持久回读、组合／恢复0错误编译、正常关闭观察及最终原件恢复完成。最终完整软件、资源数量、manifest及ZIP结果以随后包外真实交付回执为准；本段不预填这些数值。仅本地，不安装或远端发布。

FC普通已登记命名结构声明（code64），以及FB一／二维结构ARRAY中更深code64成员默认、含ARRAY成员子结构的默认表示。FC沿独立三尾记录，所有新增明确null，无FB式初值／保持字段；FB结构ARRAY沿独立value／comment模板，code64继续处理准确已识别子定义，code128成员省略并保留原位置分隔符，不生成其内部元素默认值。普通结构的根注释模板仍独立，GVT／STRU普通根不是这种默认生成。

准确非空定义、真实选择器、全部可读定义哈希、未保存内容、唯一备份、CAS及旧记录／正文／不透明字节和完整回读保护保持。FC／GVT／STRU普通根只核准确身份，不递归证明成员业务合法性；FB只遍历实际code64默认依赖，省略的ARRAY不追业务元素图。FB递归格式以工作栈、活动类型路径及共享UTF-8预算实现；循环、错名／缺失／空定义、未知标量或注释语法拒绝。嵌套空注释关闭后不加07，标量空注释仍保留07；预算沿现有65533字节CString／容器边界，不是PLC容量规则。helper缺省及既有非递归模式、sharedflat和结构改名不扩。三维、IEC上下界、FB元素ARRAY、任意显式复杂初值、ARRAY成员内部元素默认构造、未知宿主记录、FC返回类型／FCI／FC中FB实例／通用新建FC仍另待。

FC与FB均沿既有offline及editor-variables入口，明确`initial_value:null`。例如准确登记非空结构`NodeData`可用作FC普通根，`NodeData[2]`或`NodeData[2,2]`可用作FB结构ARRAY；类型存在性、原生身份与全部依赖字节须准确冻结，不把示例当默认工程。FC没有初值／保持列；FB普通结构根注释默认与ARRAY子值默认分开。

正常FC三条VAR与FB八条ARRAY有独立完整wire／手写默认对照，正式两模式空／非空及四类别另行留证。本次组合编译FCI伴随不透明三字节变化按精确前后原像单例审查并最终恢复，未将它解释为地址或增加FCI编辑能力。辅助脚本派发前失败、严格释放HCP停止与另行独立原像审查／45秒续作保留各自证据，不反写旧阶段为通过。空表声明区折叠时公共几何保护仍停止；正常展开布局并完整重读后另阶段续作，不忽略guard或宣称Computer Use恢复。UI隐藏值、显示预览与原生默认分别保留；公共签名与权限边界保持。详见[分阶段验证](validation.md)。

## s30历史本地候选：STRU命名成员与GVT普通结构引用（限定原生验收与恢复已完成）

拟议修订为`2026-11-01.s30 / CLI1.03`。三项限定原生验收、跨会话完整回读、恢复编译及最终恢复已完成：67份原件、独立59份源码和192文件集合／全部SHA均与本批基线一致；各本轮正常关闭45秒存活及精确进程事件分别留证。本段记录原生门禁完成时的状态：最终完整软件回归尚未开始，尚未构建本批包；资源数量、manifest及ZIP须由随后实际构建和包外最终回执确认，不以历史测试数或旧包清单代替。不安装、不远端发布，已安装／公开记录仍分开。范围与阶段见[分阶段验证](validation.md)。

新增范围分为三项：已有非空STRU中新增准确登记的普通命名结构成员；GVT新增含ARRAY成员结构的普通根引用；GVT新增含嵌套结构成员结构的普通根引用。STRU的两模式原生证据限已有非空结构，不提供空STRU容器构造或首成员新增资格；GVT覆盖两模式空／非空表。这里写入普通根类型记录，不展开子成员默认值，不沿业务依赖图递归证明类型或引用正确；FB中既有一层嵌套ARRAY默认构造仍是独立profile，不能混同为GVT／STRU初始化语法。

STRU新增仅有`op/name/data_type/comment`，没有`category/initial_value`、保持或地址字段；GVT结构新增必须显式`initial_value:null`，已观察保存原生初值为空。准确非空根定义、类型code/text和真实选择器核对、可读定义哈希冻结、原记录／正文／不透明字节、未保存内容、唯一备份、全工程并发CAS与完整原生／实际UI回读保护保持。GVT展开监视行与根声明分别读取；`...`预览不代替初值。工具不生成／复制地址，不添加CSV写入器，也不扩大结构改名、FC返回类型、深层默认、子ARRAY展开、三维／显式上下界或任意显式复杂初值范围。

首次组合验证真实编译有1错误：验证正文四处全局变量引用缺少`::`。原失败及其生成物缺失状态保留；限定修正正文后另一次编译在`2026-11-01 15:41:37`显示0错误、9596行。新结果不把首次失败改为通过，恢复编译另于`2026-11-01 16:28:23`显示0错误、9588行；限定原生及最终67／59／192恢复核对已完成，最终完整软件回归与ZIP仍另验。本地未安装、未远端发布；已安装／公开记录仍与本地候选分开。

| s30普通引用范围 | 路径与字段 | 本批证据状态 |
| --- | --- | --- |
| 已有非空STRU的普通命名结构成员 | 闭工程offline或table-editor-edit；op/name/data_type/comment，无初值／地址 | 两模式非空限定原生验收与恢复完成；不宣称空STRU首项资格，最终软件／ZIP另验 |
| GVT普通结构根含ARRAY成员 | 两模式空／非空，显式initial_value:null；不生成子值 | 两模式空／非空限定原生验收与恢复完成；最终软件／ZIP另验 |
| GVT普通结构根含嵌套成员 | 同一准确非空根资格，不递归业务证明，不套FB默认模板 | 两模式空／非空限定原生验收与恢复完成；最终软件／ZIP另验 |

以下s29及更早段落保留历史范围；当前三项普通引用资格仅由本节细化，不把旧FB默认展开或历史通过移作本批完整验收。

## s29历史本地范围：FB嵌套结构及含ARRAY成员结构默认

本批拟交付`2026-11-01.s29 / CLI1.03 / 91文件`，实际构建、原生验收、软件回归及ZIP状态以包外本批最终回执为准。仅本地，不安装或远端发布；安装/公开此前记录仍s24，s28及更早交付、失败和恢复证据保持各自原范围。

限定LiteST FB VAR/IN/OUT/INOUT，两模式空/非空新增沿既有入口，均显式`initial_value:null`。普通结构新增使用根成员comment模板：准确识别的nested结构成员(code64)及ARRAY成员(code128)有非空原生注释时保留`成员:=`、原生07分隔及原comment；不生成其值、不递归业务依赖。成员按根定义原序，分隔符保持已观察的原位置规则，全部注释为空则默认空串。

嵌套结构的一/二维ARRAY采用独立value/comment模板，仅展开一层nested成员，其child必须为准确已登记且已冻结的已验flat scalar定义。child逐成员输出已知默认值、原生07及原comment，再接根成员07及原comment；不是普通结构的comment-only模板。更深nested、ARRAY child、未知描述及默认、显式复杂初值、三维/IEC上下界、FB元素ARRAY仍需独立实现和证据，不凭本批扩大。

组装nested默认串时按UTF-8字节使用既有writer的65533字节CString上限与原生容器上限的较小值，预留维度包装并在根/child追加前检查预算；越界早拒，不先构造超大中间串。这是既有文件格式及内存边界，不增加PLC容量、成员数或业务规模限制。

这两种默认profile只由FB新增路径显式启用。GVT普通结构新增、STRU普通命名成员新增和结构改名等既有strict资格保持；不把FB默认语法套到其他宿主。准确原生code/text、定义和身份冻结、未保存内容、并发、唯一备份、旧记录/正文/不透明字节及完整原生/实际UI回读继续保护；语义由AutoShop编译检查，不修改网络配置或推算地址。

普通结构UI隐藏初值可能大写、排序，与native全文分开记录；本批nested ARRAY的hidden等于native仅为所观察profile，不推广到所有复杂类型。源码契约、合成案例及实际指纹在包外维护，公共签名35个保持；合成测试、正常保存oracle、两模式持久回读、组合/恢复编译及关闭观察分别计证。以下s28及更早章节仅保留历史范围，旧限制只由本节明确新增部分细化。

## s28历史本地候选：FB结构ARRAY默认与特殊成员注释

s28历史本地候选为`2026-10-31.s28 / CLI1.03`，本批范围为含BYTE/IP标量成员的已登记扁平结构在FB一/二维ARRAY中的默认构造，以及已观察结构成员特殊注释在普通/ARRAY初始化模板中的保留。两模式沿现有入口覆盖VAR/IN/OUT/INOUT，新增统一传`initial_value:null`；默认由限定原生profile生成，不由调用者拼接复杂初值。具体原生、软件验证和编译结果以包外本批最终回执为准；不安装、不远端发布，实际安装/公开仍s24。本地s27/s26/s25及原失败证据保持原范围。

定义内BYTE/IP直接成员继续没有category或initial_value字段。要求准确登记、根定义哈希冻结及各成员布局完整识别；身份、未保存内容、并发、唯一备份、旧记录/正文/不透明字节、完整原生及实际UI回读保护保持。普通结构的UI隐藏初值与原生全文可能不同，ARRAY在本批profile中另行核对，不能把隐藏栏或`...`预览当作原生串。

未知嵌套默认、三维、显式上下界、FB元素、任意显式复杂初值、未知控制字符及其他宿主新默认语法不扩张。EtherNet/IP导出等工程语义交AutoShop编译检查，不自动修改网络配置或推算地址。源码契约1.2.0/r39及合成示例在包外维护；实际案例数和代码指纹以源码契约JSON为准，35个公共签名保持，合成验证不等于原生验收。

以下s27及更早章节是历史范围；旧限制仅由本节明确新增范围细化，旧成功不改标签为s28。

## s27历史本地候选：BYTE/IP ARRAY与普通扁平结构引用

s27历史本地候选为`2026-10-31.s27 / CLI1.03`，仅本地校验，不安装或远端发布；s26/s25原交付及验证记录保留，实际安装/公开仍s24。具体原生、软件验证和编译结果以包外本批最终回执为准，资源数量与完整性以实际manifest和check_bundle为准。

两种模式支持BYTE与IP元素的一/二维ARRAY，在LiteST FB、FC、STRU直接成员及GVT分别沿各宿主独立profile执行；例如`BYTE[2]`、`BYTE[2,3]`、`IP[2]`、`IP[2,3]`。另支持准确登记、含BYTE/IP成员的扁平结构普通引用：FB VAR/IN/OUT/INOUT与GVT。继承s26直接标量及s25既有ARRAY范围，不重复把旧能力列为本批新实现。

新ARRAY和普通结构引用均明确`initial_value:null`；STRU成员仅op/name/data_type/comment，没有category或initial_value。FC保留独立三尾字段且没有原生初值，不由此开放FC普通结构引用。FB数值ARRAY和GVT ARRAY沿已观察空原生默认，普通结构FB注释默认与GVT空原生默认分开核对；实际隐藏值、预览及原生串各自完整读取，不从位长、预览或标量IP默认值推算数组布局。

含BYTE/IP标量成员的结构ARRAY默认构造、未知nested默认、三维、显式上下界、FB元素ARRAY及任意显式复杂初始化不由本批开放。保留准确类型/登记、定义哈希、未保存状态、并发、唯一备份、原记录/正文/不透明字节、完整回读和非目标保护；写出、保存、重开回读及编译分别记证。EtherNet/IP导出标签等工程配置对成员类型另有语义限制，声明格式受支持不等于所有网络对象均可编译；语义交AutoShop编译检查，不自动更改业务网络配置，也不通过猜地址、改UI映像或修改缓存绕过完整回读。

源码契约1.2.0/r38、77合成案例/35公共签名在包外维护，不在portable包内；合成验证不代替原生保存、持久回读或编译验收。

FB ARRAY注释的原生快照保持raw `comment`，实际编辑器显示及新增保存核验仅应用已观察映射：0x01→`[`、0x02→`]`、0x05→`,`。其他字符仍精确比较；本批不是通用注释编码器，不改原记录或不透明字段，不推定FC、STRU、GVT及未知控制字符的对应语法。

以下s26/s25及更早内容保留各自历史范围；旧限制仅由上述明确新范围细化，旧成功不追认为s27成功。

## s26历史：BYTE/IP直接声明

该历史本地修订为`2026-10-31.s26 / CLI1.03`，不安装、不云端发布；本地s25已完成并保留历史证据，实际安装/公开仍为s24。具体原生、软件验证和编译结果以包外本批回执为准，资源数量与完整性以实际manifest和check_bundle为准。

四宿主两模式沿既有offline、editor-variables及table-editor-edit新增，FB支持四类别，STRU仅直接成员。BYTE原生类型码8192、IP4096，IDE默认分别为`0`和`192.168.1.0`；GVT位长8/32。FB VAR/IN/OUT及GVT用明确字符串初值，FB INOUT及全部FC用JSON null；FC没有原生独立初值字段，STRU直接成员没有category/initial_value。IP沿已观察ATL文本控件写入并完整回读原文，不转换为推算地址。共享descriptor不开放BYTE/IP ARRAY或含这些成员结构的默认构造，未知复杂默认串仍准确报告未实现。请求字段和示例见[变量和表](data-editing.md)，保存、回读、编译及恢复各阶段见[验证](validation.md)。源码契约r37/73案例/35签名属于包外源码契约，不作为portable资源数。

## ARRAY范围：s25本地已完成，尚未部署

当前安装和公开包仍为s24/CLI1.03；以下ARRAY已完成s25本地完整包及限定验收，历史证据保留，不能向旧安装提交新请求或修改安装清单绕过。s26本地候选沿用该限定范围，本批新增BYTE/IP直接声明，不扩大数组元素或默认构造资格。文件沿offline schema1/targets/variable_operations，编辑器沿既有editor-variables、table-editor-edit；具体字段与示例见[ARRAY调用](data-editing.md#array新增开发)。

| 开发范围 | 现有证据与边界 |
| --- | --- |
| BOOL/INT/DINT/REAL一/二维ARRAY | FB/FC/STRU/GVT已有相应正常保存样本和编码；s25正式两模式、持久回读、编译及恢复证据见验证页；s26最终结果见包外本批回执 |
| STRING默认128/20一/二维ARRAY | 四宿主均已取得正常保存样本及相应完整候选exact；默认128原生保留STRING<128>[2]、UI可见STRING[2]，明确20二维为STRING<20>[2,3]，容量和UI别名分别核对 |
| 已登记结构元素ARRAY | FB五条默认模板变体已逐字节对照（四根定义，含一/二维）；FC三条、STRU两条、GVT三条正常保存已取得，GVT使用独立空原生初值，不套FB模板；四宿主全部16组正常配对/42新增记录整文件exact |
| 其他维数/元素或递归初始化组合 | 尚待独立样本、布局和验收，不由选择器候选或上述能力推定支持，也不写成永久禁止 |

新复杂默认`initial_value:null`，STRU成员无category/initial_value。正文/引用由调用AI组织，工具不自动同步或证明业务语义。旧未知ARRAY通过可选`array_type_verification`列出partial和具体未解释字段，保留旧记录/不透明字节与完整UI快照；这不是全部原生字段已核。无关未知数组不递归阻断已支持目标，新目标未知布局仍停止。工程身份、并发/哈希、唯一备份、完整回读、正文及非目标保护保持。以下s24与更早段落继续记录已交付范围，其ARRAY待办不代表开发源码没有进展。

一维写`Element[n]`、二维写`Element[n,m]`，例如`INT[3,2]`而不是`INT[3][2]`。本批是正整数长度的已观察原生语法，不凭此推算任意显式上下界、三维或PLC容量上限；未知组合按字段及值说明未实现。结构元素要求准确登记根名称/定义哈希，不做业务类型依赖证明；FB数组默认模板独立于普通结构变量的注释模板，不由调用者手拼初始化串。

s24补齐含REAL、规范STRING容量描述及BOOL/INT/DINT成员的已登记扁平结构变量与FB四类别接口，两模式均显式null默认初始化。FB保留原生注释模板，GVT保持独立空原生串；6/8分隔符、CRLF及STRING容量按已观察profile保留，不从显示预览推算地址。正常IDE12条记录跨3份完整保存文件与候选逐字节一致；非空两模式完整回读及显式正文纠正后的组合编译已有证据，阶段及恢复范围见[验证](validation.md)。ARRAY、嵌套、显式复杂初值及未知初始化语法仍另项扩展，不增加业务引用同步。

s23已交付2026-10-30.s23/CLI1.03/89文件，指定安装与GitHub953c137全文件一致。其REAL/STRING直接声明覆盖FB/FC四类别、结构成员和GVT，空/非空完整回读、组合/恢复0错误及1852项回归已有交付证据。当前安装能力以实际skill_revision和bundle_verified核对；具体JSON见[变量与表](data-editing.md)和[离线编辑](offline-editing.md)，历史验收不代替调用者本次工程验收。

s22限定原生验收完成：独立[项目登记基线](project-registration.md)可在未知HCPP头尾保持原样时显式用于已列出的扫描、声明编辑和正常创建CLI，默认strict及旧正文凭据不变。FC离线正文仅接受匹配且已观察全零行字段的输入，写入保留完整旧行表，允许输出正文/行表数量不同；不造新LF表。empty02同一安全副本正式scan、FC声明、FB初始化、结构创建和空FBI两项已重开完整回读，2026-10-29 21:03:55组合0错误；第三项与恢复均完成，14根原生exact并干净关闭；该能力随s22已交付。

s20已实现方法二点限定库类型及已登记LD功能块引用：LiteST宿主VAR使用editor-variables，全局FBI使用instances-editor-add的FB专用真实选择器。准确根定义和可读文件哈希取代递归业务依赖证明；未登记点限定VAR先为`ide_resolved`，保存后依据原生64/256确认实际类型。空表及只有复杂声明的FB表支持备份后默认行和延后选择器预检。方法二未登记单段库名、直接修改LD宿主仍待。正常保存、重开完整回读、组合及恢复0错误编译已限定验收；1623项回归通过（1项主机权限跳过），不以历史结果代替本次调用验收。示例及执行细节见[变量与表](data-editing.md)。

s21方法一库/已登记LD实例已限定验收：LiteST宿主VAR库add可用`type_kind:"function_block"`显式选原生256种类，FBI天然FB、不加此字段。直接HCP识别准确登记LD原名称，不解析图形；VAR原生类型文本大写，FBI原样，null请求/空默认初始化。库存在性及语义交编译，外部安装库不宣称被冻结。正常样本10记录exact/3整文件exact、正式单项/批量check/build/apply及非目标保持已过；重开独立分类3个新FBI flags 0→256、其他49源exact，完整读表和两次0错误编译均通过。此为s21验收记录，不替代调用者本次工程验收。

平面结构的混合空/非空成员注释两模式及正规rename采用同一已观察默认模板，s24扩至REAL与规范STRING成员；按原成员末项位置保留分隔符，末尾`, `不得trim。全空仍为空串；原生6/8分隔符及CRLF保留，不能用显示文字覆盖原生串。CRLF真实新增证据限VAR补充样本，其他类别有合成编码回归。GVT仍用独立空初始化串。初始化语法中的未知C0、孤立CR/LF、`(),:`以及嵌套/值初始化另待，不清空注释绕过。

FBI新增采用新行完整11列、全部名称/计数/唯一ID逐步校验，保存前后完整读表。`allocation_preview`区分显示预览和原生值；只有IDE保存的旧地址4字节准确等于写前完整UI快照、且该旧记录除这4字节外全部保持时，新增入口才接受并列`native_allocation_updates`，scope为`editor_preview_with_native_updates`；未发生此类保存差量时为`not_saved_native_allocation`。其他字段与其他默认入口仍严格检查，不能概称IDE保存永不修改旧原记录，也不能把UI预览当已保存地址。

已有FBI实例支持名称/注释/初值编辑：[用法](data-editing.md#fbi已有实例编辑)。offline修改完整原生字符串，编辑器使用正常工具箱成员初值；类型/顺序/地址及其他元数据保持，不新增业务语义证明。已有字段不要求全工程类型完整解析。文件改名不更新引用；IDE改名可能自动保存引用，事先保护全部原生源码并返回实际清单，不要求引用完整。未物化的任意嵌套界面展开、未知关联布局及超出已知字符串编码范围另待，不等同禁止普通编辑。

s18补齐全局FBI的文件模式项目FB实例追加：严格已识别双表容器、已有LiteST项目类型、null默认值、非空批量和空表首二项；完整基线/唯一备份/回读保持，正文引用由AI组织，不构造未知容器或内存地址。命令及边界见[离线编辑](offline-editing.md#全局fbi项目fb实例s18)，实际证据见[验收](validation.md)。

s17支持已登记LiteST FB内部VAR项目FB实例的文件新增，含空表首项与批量追加：initial_value:null，正常IDE已观察的大写类型文本/空默认记录，不复制初始化或地址。带结构接口、内部项目FB、已有库成员的引用定义已在独立副本加载/回读及组合编译0错误；调用正文由AI显式修改。方法二兼容实际大写显示，详见[离线用法](offline-editing.md)、[验收](validation.md)。

s16补齐严格空GVT：BOOL/INT/DINT首项及追加两模式可用；已有扁平结构首项/第二项文件模式用offline，编辑器用table-editor-edit。空表结构dry-run报告延后选择器预检且不创建行，真实执行先备份和默认行核对；仅结构表后续追加不再强制已有标量。未知空布局仍待；未知HCPP的显式项目基线见[登记说明](project-registration.md)，默认strict不变。

s15支持offline系列的已识别ST非零词法折叠缓存及增删行，原全零profile保持；相同逻辑行保留字段，新行中性初始化，未知值返回具体行/字段/值。独立37→28候选、增删行与完整回读/编译证据见[验收](validation.md)及[离线用法](offline-editing.md)。不增加自动业务引用同步。

s14补齐严格空FBI编辑器首项/第二项、dry-run延后预检和两模式删空；正式保存/重开/完整回读及恢复编译证据见[验收说明](validation.md)。不因旧引用阻止删除，不生成未知原生容器。

新增[结构成员正规改名](structure-renaming.md)：单项/批量名称及已解析ST FB关联初值成员键；不自动替换正文引用，允许调用者另改正文后编译。s25历史阶段的开发代码另识别FB128结构元素ARRAY的一/二维默认元数据：空初始化CString保持空、无需生成默认串，非空则精确旧默认匹配后只改成员键，沿用已验数组默认模板；`metadata_updates`列类型、维度和profile。非默认或未知非空格式按变量/结构/维度/profile给未实现诊断，关联FBI未知非空嵌套守卫保持，不增加业务引用门禁。此项独立副本重开回读与0错误编译已通过，原件恢复/稳定关闭及完整交付仍待，安装/公开仍s24。其余未实现字段与格式边界分别列明，不以旧白名单禁止正常工程编辑。

s11新增FC标量声明：方法二空表首项/第二项正常保存、重开回读与编译0错误已验；方法一独立FC编码的12种BOOL/INT/DINT×VAR/IN/OUT/INOUT组合从空表写入、加载/完整回读和编译0错误已验。初值仅null，旧记录/完整正文行表保持，闭工程独占/基线/备份/恢复保护保留。首次注释单元格曾超时并留下已知未保存行，经核对后受控继续；另从全新空表正式命令连续成功。不得把一次成功当桌面时序保证。FC数组/结构、返回类型及FCI仍未实现；s22限定离线正文另按匹配全零输入/保留旧表规则处理。

s10仅修复既有正文凭据路径：关闭捕获的直接HCP、当前进程/对象树、全部冻结文件及干净目标正文联合校验；HCP不可读时旧镜像差异仅作提示，不替换依赖集合。返回current_hcp_verified=false及有界registration_hint差异，不能显示为实时HCP已读取。独立副本真实捕获→同进程打开→读取→注释保存→完整回读通过；保存后旧凭据仍拒绝。其他类型目录/创建/离线资格不变，详见[凭据说明](offline-editing.md)。

s10 / CLI 1.03保留[关闭工程离线开发](offline-editing.md)：offline-export/check/build/apply/restore仅编辑已登记对象，独占HCP、全部备份、候选重建及完整回读。更新FB内部VAR结构和方法二GVT结构新增；加入[明确声明删除](declaration-editing.md)，两模式支持ST/LiteST FB、FC、结构、GVT及FBI。FB/FC/GVT/FBI可在已观察严格profile删空，STRU保留至少一成员；空FBI编辑器首项/第二项已实现。删除不查引用、不级联，语义交编译；完整性保护保留。registration-receipt仍只验证目标正文，不能用来授权类型或创建。嵌套/数组及未知行字段仍另待；s22的FC正文另有独立保留旧行表profile；混合结构成员注释在s20扩展，空GVT首项已在s16补齐。新CLI不增加service.__all__入口。

整理方式：AI 根据后台1.03代码、公共接口及既有验收报告整理  
历史汇总状态（s24至s25阶段）：s24及既有能力已交付；ARRAY正常样本编译、GVT22完整双帧读取及空表方法一写入分阶段已验，其余正式验收与新包交付进行中，尚未打包部署  
最后更新：2026-10-31

所有公共能力仍由原CLI或`autoshop_bridge.service.__all__`提供，没有新增MCP/业务API。CLI的`命令 --help`是参数事实来源；下表是可用范围，不表示每种类型组合都在AutoShop实测。

s9已观察V4.11.0.5正常界面保存：扁平结构成员注释中的ASCII `=`和`#`原样进入FB结构初始化串，独立副本INOUT端口及GVT结构变量分别完整回读、编译0错误。`(),:`等未验语法及其他未知ST行字段限制保留；s15已单独补齐可识别非零折叠缓存；详见[离线编辑](offline-editing.md)。s9未解决HCP占用或镜像实时性；s22另有独立项目基线，不扩旧正文凭据。

梯形图通过[独立读取脚本](ladder-reading.md)检查网络和引脚，也可通过[网络追加 CLI](ladder-writing.md)在已登记的 LD FB 末尾加入受支持的常开触点与 `MC_ResetFollowingError`。

| 任务 / 入口 | 输入与输出 | 副作用 / 依赖 | 实现及验证 |
| --- | --- | --- | --- |
| 梯形图文件读取：inspect_autoshop_ladder.py | 已知LD/LD型FB绝对路径；摘要、FB变量、按网络分页图元/引脚/连接及内嵌ST | 不依赖HCP或AutoShop；只读已保存文件，不读取未保存缓冲 | 已观察格式实验支持；含 V4.12.0.3 保存的独立 `.LD` 代表样本，未知布局拒绝 |
| 独立 LD 6.2 就地修改 | 精确网络／图元 ID，原触点身份或 EXECUTE 原正文哈希 | 文件方式须关闭工程，应用生成唯一备份并回读全图 | 三工位副本已重开、编译 0 错误并关闭回读，见[梯形图写入](ladder-writing.md) |
| GVT 掉电保持 | 准确变量名。gvt-retention-read 读取；offline 的 retention set 写入已观察标志 | CLI 保留文件地址，IDE 按保持区重新分配地址并可在编译时持久化 | 三工位副本的标量、结构根、结构数组根已写入并重开核对，见[变量和表](data-editing.md#已有全局变量的掉电保持) |
| GVT 软元件绑定 | `gvt-device-read`、`gvt-device-plan`、`gvt-device-apply`。V4.12.0.3 Easy522。D 区覆盖混合基本类型成员的扁平及嵌套结构根、一／二维命名结构数组、INT／DINT／REAL 标量及其一／二维数组，M 区覆盖 BOOL 标量和一／二维数组 | 工程关闭时直改，或编辑器显式保存。按区检查独立声明重叠及保持，单列已识别的 Modbus 共享 | [结构根](data-editing.md#已有结构体根绑定-d-区) · [结构数组](data-editing.md#已有结构体数组绑定-d-区) · [标量与一维数组](data-editing.md#已有标量和一维数组绑定-d-或-m-区) |
| GVT 全局变量原位改名 | `offline-*`、`table-editor-edit`。以准确原名预检，保留声明位置及原生地址 | 正文引用可在闭态计划中明确更新。编辑器保存回显监视 CSV 刷新 | [改名和回读](data-editing.md#已有-gvt-全局变量原位改名) |
| 梯形图窗口读取：inspect_autoshop_ladder_editor.py | 工程/对象/PID；普通图完整复制后分页、变量或物化ST控件 | Windows/已打开标签；可显式激活，复制有选择/剪贴板副作用；不改逻辑/保存 | 普通LD/FB已验，含ST整图复制禁止，物化控件不证明完整实时混合图；具体恢复边界见读取说明 |
| 工程摘要/扫描：project-summary、scan | 绝对工程目录或唯一HCP；有界摘要或完整JSON文件 | 读取磁盘/登记镜像，可能标记possibly_stale；不反映未保存缓冲 | 已实现，既有工程只读验收；完整编译器语义未实现 |
| 检索：code-context、code-query | 定义、引用、直接影响、变量读写；`callers --include-ladder-calls` 另取 LD 调用位置、实际引脚、EXECUTE 调用及 LiteST 具名实参 | 磁盘只读，`coverage=partial`。读写结果提供证据和未判定计数 | [调用点](declaration-editing.md#查-fb-和子程序的调用点) · [读写位置及编辑器跳转](declaration-editing.md#查变量的读取和写入位置) |
| 正文：export、source-read/patch/restore | 原生ST/FB/FC→工作目录source.st；唯一原文补丁/哈希→差异、片段、备份 | 导出/补丁写外部工件；variables.json只读 | 已实现；限定正文及增删行有原后台用户编译证据 |
| 闭态正文写入：offline-export/check/build/apply | 直接 HCP、完整 UTF-8 正文和计划摘要 | 已识别的 ST、LiteST FB、FC 可增删正文行，按原生布局处理行表 | [命令与验收范围](offline-editing.md) |
| FC离线正文：offline系列 | 登记FC、source_file及整工程基线；保留旧行表的完整候选 | s22仅匹配/全零行字段输入，输出可滞后，之后须正常IDE重新取得匹配基线 | 2→4输出4/2、4→1输出1/4两整文件候选与IDE exact；最终组合及恢复均0错误，原14份根原生exact |
| 项目登记：project-registration-capture及显式baseline参数 | 闭工程直接HCP、PID、外部新output；实时树/全部文件证明 | 捕获不关开；原正文凭据不扩权；保存后旧基线失效，创建后须刷新持久登记 | s22未知头尾保持，正式扫描/声明/FB初始化/结构创建/空FBI2项限定通过，详见[登记说明](project-registration.md) |
| 正文编辑器：editor-open/read/sync/save/close | 工程、准确程序名、可选PID、工作目录/快照；缓冲/保存/回读状态 | Windows/已打开工程；可自动打开标签，sync默认不保存 | 已实现；ST/FB/FC正文限定场景保存及人工编译已验，其他版本/桌面未验 |
| FB/FC变量：editor-variables | schema=1操作清单、原生哈希；整表和保存结果 | 改缓冲，显式保存；复杂类型/依赖和整表保护 | 已实现限定范围，见[变量操作](data-editing.md)；并非所有组合现场验收 |
| REAL/STRING直接声明新增：offline系列、editor-variables、table-editor-edit | FB/FC四类别、STRU成员、GVT声明；裸STRING默认128或明确`STRING<n>` | 沿原身份/基线/备份/完整回读；FB普通初值/GVT为原文，FB INOUT及FC为null；UI裸STRING和原生容量分别核对 | s23已交付：12整文件等价，两模式空/非空正式入口、完整回读及组合/恢复0错误，1852项回归及89文件完整包通过 |
| 含REAL/STRING的扁平结构变量/FB接口：offline系列、editor-variables、table-editor-edit | 准确登记的结构名，FB VAR/IN/OUT/INOUT或GVT、initial_value:null | code/text与STRING容量核对；旧记录/完整opaque/正文及定义冻结；FB模板与GVT空串独立 | s24实现；正常IDE12记录/3整文件exact，非空两模式完整回读及组合编译有证据；实际空表/恢复范围见验证参考 |
| 结构/GVT：table-export/check/build/apply、table-editor-read/edit/close | 独立table工作目录/changes.json；成员/声明、候选、备份、保存结果 | 文件及编辑器两模式；GVT新增核对全部同目录GVT | BOOL/INT/DINT及s23 REAL/STRING直接新增已有交付；结构引用新增方法一仍走offline系列，ARRAY或未知初始化布局不由这些能力推定 |
| 全局FB实例：instances-editor-read/add、offline系列 | 准确表名、清单、FBI哈希；完整表、备份、分配预览与实际地址更新清单 | 方法二非空/严格空表使用FB专用选择器；方法一s21扩展已登记LD/点限定库FB，天然256且无type_kind；保存不等于编译 | s20方法二库/LD已有联合验收；s21方法一正常样本及单项/批量磁盘流程通过，完整读表和组合/恢复0错误编译通过，本包提供；任意容器构造未实现 |
| 明确删除：declarations-read、editor-declarations-delete、offline系列 | 准确对象/模式、文件及记录哈希、delete清单；候选/缓冲/保存/回读分阶段状态 | 不检查引用、不级联；完整身份/备份/基线/非目标保护，未知布局拒绝 | 两模式、FB/FC/GVT/FBI严格profile删空已在V4.11.0.5独立副本验证；STRU末项菜单禁用 |
| 系统定义：system-variables-read | 工程+用户本机安装definitions-dir；表/类型/search有界结果及来源哈希 | 只读厂商XML，随包不带XML，不是PLC实时值 | 已实现；单型号、部分表与窗口核对，其余型号/地址单位未验；SVT不是空GVT |
| 编译反馈：build-baseline/report | 本轮基线与用户取得的真实日志，返回 reported_pass/fail 或未解析诊断 | 写报告，compile_freshness=unverified | 真实故意错误和修复有历史人工反馈。主动编译及取证使用上方 `compile-run` |
| 多对象：change-check/run | source/table步骤及依赖计划；逐步日志、失败及未执行清单 | 同一组同一种模式；editor步骤保存；无原子性/自动回滚 | 已实现；两步历史保存/编译通过，中断恢复仅自动检查；变量新增不在组内 |
| 新建：object-plan/create；object-dialog/create-st | 新版计划指定 litest-st、ld-subprogram、litest-fb 或 structure，以及对应的内容、名称和工程基线 | AutoShop 生成容器和登记，`--save-project` 显式保存工程。pending 需关闭直读 HCP 确认 | 新版四类已验关闭后直接登记。旧版结构和 FB 沿已有入口，旧版普通 ST 从对话框接手 |

原后台现场基准：Windows10、AutoShop V4.11.0.5、Python3.9.1；308项回归是V1.02历史自动结果。Python3.12仅更早阶段离线检查，不是当前新增能力或真实IDE已验。分发包的实际本轮结果见[验收说明](validation.md)，不能继承为本包已做真实编译。

默认 scan 和公共 service 对梯形图返回 `language=LD` / `ladder_not_supported`。梯形图读写的专用入口见上节。排序、硬件与轴/总线配置、PLC 下载/启停/强制 IO、MCP、安装器、异步进度/取消、稳定业务错误码及自动编译均在交付范围之外。
## 同工程复制对象

保存并关闭工程后，用 `offline-copy-plan/apply` 在同一工程把已登记的普通 LiteST／LD 子程序、LiteST FB、LD FB、ST 型 FC 或结构体复制为新名称。每个 `--copy` 写一组 `源=新名称`，源传入精确的登记名称或文件名。普通 LiteST 经 AutoShop 改名后若文件名和 Caption 为大写，也可传入精确的树上 Alias。子程序的新名称使用完整 `SBR_` 前缀。多个 `--copy` 可以一起核对。

```powershell
python -B $bridge offline-copy-plan --project $project --copy SBR_CellRun=SBR_CellRunCopy --copy FB_CellCycle=FB_CellCycleCopy --output "$artifacts/copy-plan.json"
python -B $bridge offline-copy-apply --plan-file "$artifacts/copy-plan.json" --expect-plan-sha256 $planHash --backup-root $backups --experimental
```

预检回显源文件、目标名、登记号、原声明类型和调用候选。已有程序、实例及引用保留。LD 中已有内嵌 EXECUTE 时，复制体使用新父登记及相应的新子登记。应用报告 `landed`、`pair_verified` 和唯一备份。确认后在 AutoShop 重开工程并执行全部编译。

### 成组派生 LiteST 模块

派生 LD 或 LD FB 时，先检查 `output_review`。它按已识别的普通线圈名称列出现有和派生位置、组内重复、跨文件与跨组共享，以及无法读取的对象。FB 局部变量按文件区分。这里不推断别名、设备地址是否空闲或控制行为。未指定改动的输出保持原值。

要明确重绑某个新对象的普通 M 线圈，在该组提供 `coil_operands` 数组。每项必须同时指定目标文件 `target`、网络序号 `network`、图元标识 `element_id`、原操作数 `expected` 和明确选定的新操作数 `value`。按每个写入点分别审查，不替换其他触点或自动分配地址。核对所有重复写入点、外部引用及重开后的编译警告。

跨工程使用时，两个工程都须关闭。源与目标应为不同目录且机型及版本相同。目标仍传 `--project`。只处理列出的对象，跨工程时 `globals` 和 `instances` 留空。未映射的依赖沿用原名，需在目标逐项复核。对普通 LD 的直接 CALL 和已识别内嵌 ST，可按组重绑。需要改写未支持的图形操作数时停止。

```powershell
python -B $bridge offline-copy-plan --project $targetHcp --source-project $sourceHcp --module-groups "$artifacts/groups.json" --output "$artifacts/module-plan.json"
```

复核每组的对象、原登记、共享引用、EXECUTE 子登记和目标候选。计划和备份放在两个工程之外。应用后检查 `source_files_verified` 和目标原生回读。文件验证后另行重开离线编译。

关闭工程后，将每组需要独立的结构体、LiteST FB、ST 型 FC、普通 LiteST 子程序、全局变量和全局 FB 实例按原名与新名写入 `groups.json`。可向 `groups` 追加另一组，同一源允许在不同组重复使用。每个组的全局变量和实例映射可留空。

```json
{
  "schema": 1,
  "groups": [
    {
      "name": "CellOne",
      "objects": [
        "ST_CellCfg.stru=ST_CellOneCfg",
        "FB_CellCycle.FB=FB_CellOneCycle",
        "SBR_CellDispatch.ST=SBR_CellOneDispatch"
      ],
      "globals": {"gCellCfg": "gCellOneCfg", "iCellResult": "iCellOneResult"},
      "instances": {"fbCellCycle": "fbCellOneCycle"}
    },
    {
      "name": "CellTwo",
      "objects": [
        "ST_CellCfg.stru=ST_CellTwoCfg",
        "FB_CellCycle.FB=FB_CellTwoCycle",
        "SBR_CellDispatch.ST=SBR_CellTwoDispatch"
      ],
      "globals": {"gCellCfg": "gCellTwoCfg", "iCellResult": "iCellTwoResult"},
      "instances": {"fbCellCycle": "fbCellTwoCycle"}
    }
  ]
}
```

```powershell
$plan = python -B $bridge offline-copy-plan --project $project --module-groups "$artifacts/groups.json" --output "$artifacts/module-plan.json" | ConvertFrom-Json
python -B $bridge offline-copy-apply --plan-file $plan.plan_file --expect-plan-sha256 $plan.plan_sha256 --backup-root "$artifacts/module-backups" --experimental
```

预检列出各组的声明、类型和原位源码绑定。查看 `shared_calls`、`shared_symbols`、`shared_types` 及实例的 `shared_type` 确认保留的原依赖。源码重绑按词法位置及已知声明作用域核对，保留注释、字符串、具名实参标签和成员名。新 GVT 行沿用已支持的初值和保持属性，结构体和数组需要原生默认初值。新变量及实例的地址由 AutoShop 编译分配。应用返回实际 `landed` 及原 GVT、FBI 和登记备份。

已验 V4.12.0.3 Easy522 同工程派生两组结构体、LiteST FB、普通 LiteST 调度、GVT 和全局实例，重开编译核对分配。调用调度程序仍使用独立的 MAIN 网络计划。含内联 VAR、未知声明布局和其他 LD 图形引用的重绑需单独处理。

## 工程对象改名和删除

V4.12.0.3 平面程序根支持普通 LiteST 改名和普通 LiteST／LD 删除。`--object` 选择一个精确登记名称、Alias 或文件名。改名传完整的新 `SBR_` 名称。预检列出识别到的直接 LiteST／LD 调用及无法读取的程序。引用保持原文，应用前由调用者决定如何处理。删除含 EXECUTE 的普通 LD 时，会移除与图元准确匹配的子登记。幸存程序的 HCP ID 和 POUID 保留，闭态新建普通程序会复用最先空出的登记号及 POUID。

工程保存并关闭后，可预检并提交文件模式计划。返回 `pair_verified` 后在授权内重开工程并执行全部编译。

```powershell
$plan = python -B $bridge offline-program-plan --project $project --action rename --object SBR_Old --new-name SBR_New --output "$artifacts/program.json" | ConvertFrom-Json
python -B $bridge offline-program-apply --plan-file $plan.plan_file --expect-plan-sha256 $plan.plan_sha256 --backup-root $backups --experimental
```

编辑器使用同一工程和进程的项目登记基线。应用调度原生操作并显式保存，回执中 `editor_program_saved_pending_readback` 表示待正常关闭后核对登记。关闭属于独立的已授权动作，再用本次 `run_file` 和摘要核对实际持久登记及文件。改名后可能出现持久文件名大写的原生布局，可用树 Alias 和项目登记基线执行 `editor-read`。

```powershell
$plan = python -B $bridge editor-program-plan --project $project --action delete --object SBR_Obsolete --project-registration-baseline $registration --pid $appPid --output "$artifacts/program.json" | ConvertFrom-Json
$run = python -B $bridge editor-program-apply --plan-file $plan.plan_file --expect-plan-sha256 $plan.plan_sha256 --project-registration-baseline $registration --pid $appPid --backup-root $backups --experimental | ConvertFrom-Json
```

```powershell
python -B $bridge editor-program-verify --run-file $run.run_file --expect-run-sha256 $run.run_sha256 --output "$artifacts/program-verified.json"
```

请求失败时，先看 `dispatch_attempted`、`removal_dispatched`、`save_attempted`、`landed` 或 `files_changed`，并保留 `backup_run` 下的备份及计划。写回、登记持久化、编译分开确认。

## 程序树分组

AutoShop V4.12.0.3 可在程序块、FB 及 FC 分类分组。`--category program|fb|fc` 默认为 `program`。`--to /` 选择当前分类根目录，子目录使用精确路径，例如 `Gantry/Calibration`。`--create` 写目录名，`--move` 写准确的登记名称、文件名或 Alias。预检回显前后成员，移动保留登记、原生对象文件和实际调用。同一组内按 AutoShop 的名称顺序显示。

整目录操作按分类内的完整路径定位。`--rename-folder PATH --new-name NAME` 原位改名，`--move-folder PATH --to PARENT` 整组迁移，预检列出随行的登记对象和子目录变化。`--delete-folder PATH` 只接受空目录，有成员或子目录时先将其移出。名称冲突、移入自身子树和分类根删除会在预检拒绝。

```powershell
python -B $bridge program-folder-read --project $project
$plan = python -B $bridge program-folder-plan --project $project --create Gantry --output "$artifacts/folder.json" | ConvertFrom-Json
python -B $bridge program-folder-apply --plan-file $plan.plan_file --expect-plan-sha256 $plan.plan_sha256 --backup-root $backups --experimental
```

```powershell
python -B $bridge program-folder-read --project $project --category fb
python -B $bridge program-folder-plan --project $project --category fc --move FC_Probe --to Calibration --output "$artifacts/fc-folder.json"
python -B $bridge program-folder-plan --project $project --rename-folder Gantry/Calibration --new-name Commissioning --output "$artifacts/rename-folder.json"
python -B $bridge program-folder-plan --project $project --move-folder Gantry/Commissioning --to / --output "$artifacts/move-folder.json"
python -B $bridge program-folder-plan --project $project --delete-folder Gantry --output "$artifacts/delete-empty-folder.json"
```

闭态应用只更新 `folder.txt` 的目标区段。编辑器以当前进程的项目登记基线为准，在原生树中创建、改名、移动或删除空目录。拖动需要 AutoShop 在前台且两个树节点能同时显示。编辑器应用正常保存，按任务授权关闭后再执行持久核验。

```powershell
$plan = python -B $bridge program-folder-plan --project $project --move SBR_Probe --to Gantry --project-registration-baseline $registration --pid $appPid --output "$artifacts/move.json" | ConvertFrom-Json
$run = python -B $bridge editor-program-folder-apply --plan-file $plan.plan_file --expect-plan-sha256 $plan.plan_sha256 --project-registration-baseline $registration --pid $appPid --backup-root $backups --experimental | ConvertFrom-Json
```

```powershell
python -B $bridge editor-program-folder-verify --run-file $run.run_file --expect-run-sha256 $run.run_sha256 --output "$artifacts/move-verified.json"
```

复编时如 AutoShop 只按其显示顺序重排程序目录，回执以 `verified_program_folder_order_change` 记录前后摘要及备份。遇工程或组成员变化，应查明差量并重新预检。

## 跨工程导入 FB 和结构体

适用于两份同型号、已关闭的 AutoShop V4.12.0.3 工程。按对象的准确登记名称选择，一个计划可导入 LiteST FB、LD FB、结构体及普通 LiteST／LD 子程序。预检沿声明递归收集项目 FB 和结构体类型，以及可识别的 LiteST 调用。供厂商结构使用的 `--system-definitions-dir` 指向实际安装的 `xml` 目录。预检冻结相应 XML。

```powershell
$plan = python -B $bridge offline-import-plan --source $sourceHcp --target $targetHcp --object PressComm --object OfflineImportProbe --object SingleAxisCtrl --system-definitions-dir $definitions --output "$artifacts/object-import.json" | ConvertFrom-Json
if ($LASTEXITCODE -eq 0) {
    python -B $bridge offline-import-apply --plan-file $plan.plan_file --expect-plan-sha256 $plan.plan_sha256 --backup-root "$artifacts/import-backups" --experimental
}
```

计划区分新增、原生字节相同的已登记对象、同名冲突和缺失依赖。有冲突时整批停止。应用核对两工程哈希、备份目标登记和 `folder.txt`，写入完整原生对象并读取全部目标字节。`pair_verified` 表示文件和登记均已核对。失败时检查 `landed`、备份及 `receipt.json`。重复预检的同名同内容对象返回 `already_present`。

覆盖直接根目录中的已识别对象。LD FB 和普通 LD 子程序的内嵌 EXECUTE 会按目标工程重新分配 `_STB` 引用和 HCP 子登记。`embedded_bindings` 返回原、目标引用、图元位置及正文摘要。重复导入时按目标登记核对引用对应关系以及其余原生内容。

### 带调用的普通 LD 子程序

`--object SBR_ImportTop` 可选普通 LD 子程序。预检沿无参 `CALL` 查找普通 LD 或 LiteST 被调子程序，沿已识别的 `CALL_FB` 查找所需项目 FB 和全局实例。回执给出调用图元、原与目标登记号，以及普通子程序的 `source_pou_id` 和 `target_pou_id`。CALL 保留原目标名称、条件、图元和接线。

```powershell
$plan = python -B $bridge offline-import-plan --source $sourceHcp --target $targetHcp --object SBR_ImportTop --output "$artifacts/call-import.json" | ConvertFrom-Json
if ($LASTEXITCODE -eq 0) {
    python -B $bridge offline-import-apply --plan-file $plan.plan_file --expect-plan-sha256 $plan.plan_sha256 --backup-root "$artifacts/import-backups" --experimental
}
```

`instances` 显示目标复用和新增。已有同名实例需匹配大小写、类型、初值和注释。新增实例在保留其他 FBI 记录的前提下追加，地址由目标工程编译分配。备份包含修改的 FBI、HCP 及目录文件。导入后重开核对工程树及调用，执行离线编译。普通 LD 的自动迁移覆盖已观察的调用布局及其所需全局 FB 实例。调用内部的业务符号、其他全局变量、库和跨型号配对须逐项核对。

### 带本地实例调用的 LD FB

在 V4.12.0.3 Easy522，`--object BridgeInnerCalls` 可导入已保存的 LD FB 及其一入一出项目 FB 调用。预检要求调用使用本块准确的 `VAR` 实例声明，沿声明和图元定位被调 FB。调用记录在 `dependencies` 标为 `ladder_local_fb_call`。本地实例、引脚和连线随 `.FB` 原生文件保留，全局 FBI 的迁移单由普通 LD 等已识别的全局引用触发。缺少本地声明时返回 `unresolved_ladder_local_instance`。同版支持闭态新建本地 LiteST FB 实例，并以文件或编辑器模式接入一入一出的 BOOL 调用。[本地声明和接线](ladder-writing.md#在-ld-fb-内接入本地实例调用)

## Modbus TCP 配置

工程保存关闭后，可以读取、筛选和比较 `TcpModbusConfig.cfg`。连接和映射行的编号从 1 开始。读取的功能码是协议值，如 3 对应 03，`function_selector` 是原生枚举。远端起址使用配置存储的数值，循环触发以毫秒返回，事件触发保留原条件。名称为空且端口为 0 的原生连接仍可读出。

下面的 `$sourceHcp` 和 `$targetHcp` 为两个独立的准确 HCP 路径。用本次读取的连接序号。源映射可按 `--local` 或原始 `--row` 选取，两种方式各自可重复传参。

```powershell
python -B $bridge modbus-tcp-read --project $sourceHcp --connection 1 --local D33 --local D35 --local D37
python -B $bridge modbus-tcp-diff --left $sourceHcp --right $targetHcp --left-connection 1 --right-connection 1
$plan = python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --target-connection 1 --local D33 --local D35 --local D37 --output "$artifacts/mbtcp-plan.json" | ConvertFrom-Json
# 确认 $plan.status 为 modbus_tcp_import_ready，复核 $plan.records 后应用。
$planHash = $plan.plan_sha256
python -B $bridge modbus-tcp-import-apply --plan-file "$artifacts/mbtcp-plan.json" --expect-plan-sha256 $planHash --backup-root "$artifacts/backups" --experimental
```

`modbus-tcp-diff` 的 `parameter_changes` 给出连接属性的前后值。`mapping_changes` 按同一对连接中两边都唯一的本地操作数配对，附两侧原始行号，逐项给出站号、协议功能码、远端起址、本地范围、长度、循环或事件条件、重试等字段的前后值。原始 `added`、`removed` 和共同原生行的顺序检查均返回。两边有同名候选且无法唯一配对时，`ambiguous_local_operands` 列出原始行号。默认按原生差异报告迁址或改名。可用重复的 `--local` 参数缩小自动比较范围。

核对已确认对应关系的迁址、符号改名或重复行时，明确两边连接编号，并重复传入 `--row-pair 左行=右行`。两侧均使用筛选前的一基行号，各行在自己一侧只参与一次显式配对。`matched[].row_pairs` 返回双方的原始行号、本地操作数、行 SHA-256 和逐字段差异。`fields:{}` 表示所核对字段一致。显式配对独立于 `--local`。原生增删仍按正常范围返回，自动字段配对跳过显式选中的行。

```powershell
python -B $bridge modbus-tcp-diff --left $sourceHcp --right $targetHcp --left-connection 1 --right-connection 1 --row-pair 8=8 --row-pair 9=9
```

#### 导出配置审查清单

`modbus-tcp-review` 在工程关闭时将连接和映射导出为 UTF-8 BOM CSV。`record_kind=connection` 保留连接身份、端点、使能及空连接。`record_kind=mapping` 保留原始行号、行摘要、站号、功能码、读写方向、长度、源格式地址范围、符号绑定、轮询和重试。`--connection` 与重复的 `--local` 只筛选 CSV，原有编号保持。可用这些编号及摘要组织后续导入清单。

```powershell
python -B $bridge modbus-tcp-review --project $sourceHcp --connection 1 --local D33 --local D35 --local D37 --min-cycle-ms 80 --output "$artifacts/modbus-review.csv"
```

命令回执含工程、配置和读取到的符号表哈希。`findings` 始终审查整份配置，列出重复端点、可确定的本地范围重叠、同端点同站号同地址区的对端写入重叠，以及未解析的映射、使能和事件操作数。重叠按相交范围分组，组内可能经过其他成员相连。本地审查的 D 寄存器统一换算为位偏移，CSV 仍保留原解析的范围单位。`--min-cycle-ms` 可显式设置周期审查阈值，如 80 ms 只标出低于 80 ms 的已配置行。端口 0 的原生记录仍导出，并参与本地范围核对。对端站号及地址为配置存值。

输出须位于工程目录外且路径尚不存在。CSV 中可能触发表格公式的文本以单引号转义，机器处理原操作数或名称时可用 `modbus-tcp-read` 读取原文。

#### 用工位模板复用映射

单连接导入可用 `--transform "$template"` 提供站号及地址变换。同一份规则可用于已选目标连接或 `--new-connection`。批量清单可为每组填写独立 `transform`，配合 `rows` 或 `local` 复用读写和诊断映射。

```json
{"station_map":{"255":7,"3":9},"remote_offset":100,"local_offsets":{"D":100,"M":100}}
```

`station` 可统一设置全部选中行，`station_map` 可替换指定的原站号，两者择一。`remote_offset` 按功能码对应的远端地址单位增加或减少起址，保持映射长度。`local_offsets` 移动选中行的 D 或 M 设备地址。D 区位映射按 D 寄存器编号移动，保留显式位后缀。未配置偏移的设备区和符号地址保留，有明确 `--target-local` 时使用其目标值。事件条件继续由 `--target-trigger` 显式替换。

```powershell
$plan = python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --target-connection 2 --local D35 --local D60 --local M162 --transform "$template" --output "$artifacts/station-plan.json" | ConvertFrom-Json
# 核查移位后的地址和站号、读写方向、冲突及对端写入重叠提示。
python -B $bridge modbus-tcp-import-apply --plan-file "$artifacts/station-plan.json" --expect-plan-sha256 $plan.plan_sha256 --backup-root "$artifacts/backups" --experimental
```

每条预检回执保留原行号、变换后的站号和起止位置。地址越界、不同源行变成同一原生记录或与既有目标本地范围冲突时，整个计划无写入候选。`remote_write_overlaps` 列出变换后的选中行参与的对端写入重叠，是否保留由使用者根据工位设计判断。重复预检以目标变换后的原生记录判断是否已存在。

#### 一次新建目标连接并导入映射

把以下对象保存为 `$newConnection`。名称和 IPv4 地址应显式填写。端口默认 502，超时默认 500 ms，`enable_control` 可指定已支持的使能操作数。

```json
{"name":"Station2","ip":"192.0.2.46","port":1502,"timeout_ms":750,"enable_control":"M199"}
```

```powershell
$plan = python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --new-connection "$newConnection" --row 1 --row 2 --row 3 --target-local 1=D133 --target-local 2=D135 --target-local 3=D137 --output "$artifacts/new-link-plan.json" | ConvertFrom-Json
# 核对 $plan.status、$plan.connection_change 和 $plan.records 后再应用。
python -B $bridge modbus-tcp-import-apply --plan-file "$artifacts/new-link-plan.json" --expect-plan-sha256 $plan.plan_sha256 --backup-root "$artifacts/backups" --experimental
```

`--new-connection` 适用于目标已有可识别的 `TcpModbusConfig.cfg`。连接和映射在同一预检中核对，应用一次替换整份配置并保存一个唯一备份。目标已有同名、同端点或冲突的本地地址时，查看连接和各原始行的冲突回执。重新预检时，连接原生属性及整组映射完全相同会返回 `already_present`，应用无写盘。部分匹配的既有连接需另行使用 `--target-connection` 明确选择。`--new-connection` 与 `--target-connection` 互斥。多连接清单继续使用显式配对。

`--local` 在所选源连接内精确匹配本地起址或符号名称，忽略大小写。导入顺序按传参顺序。缺失和重复命中由 `modbus_tcp_source_selection` 返回，附带候选行号。选择重复命中的一条时，改用明确的 `--row`，如 `--row 1 --row 2 --row 3`。正式计划仍在应用时复核源与目标配置。

若两个工程的 D／M 地址安排不同，可对已选行传 `--target-local 源行号=目标起址`。始终使用原始源连接行号，包括通过 `--local` 选行时。以下示例将源 D33、D35、D37 写到目标 D41、D43、D45，长度、站号、功能码、远端起址、触发和重试保持原值。

```powershell
$plan = python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --target-connection 1 --row 1 --row 2 --row 3 --target-local 1=D41 --target-local 2=D43 --target-local 3=D45 --output "$artifacts/mbtcp-relocated.json" | ConvertFrom-Json
```

核对每行的 `local_start`、`target_local_start`、`target_local_range` 和 `target_record_sha256`，再按前述方式应用该计划。地址改写支持同设备区的裸 D、M 起址。符号映射默认使用同名目标绑定，也可用 `--target-local` 指定目标工程中类型相同的已登记符号。预检按目标实际地址和完整宽度检查所有连接和本批选行。这个参数只修改导入行的映射地址。

如果源第 2 行使用事件触发，目标工程的触发变量叫 `时间13`，而源第 4 行映射到目标的 `时间12`，可以用同一份计划导入。两种覆盖均使用原始源行号。

```powershell
$plan = python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --target-connection 1 --row 2 --row 4 --target-trigger '2=时间13' --target-local '4=时间12' --output "$artifacts/mbtcp-remap.json" | ConvertFrom-Json
```

预检按行返回 `add`、`already_present` 或 `conflict`。冲突表包括连接缺失、端点无法唯一对应、同起址异配及本地范围重叠。若不能自动匹配，按实际结果传 `--target-connection`。支持普通 D 寄存器、M 位、[全局 BOOL](#全局-bool-符号)、[全局 INT／DINT](#全局-int-和-dint-符号)、[全局 REAL](#全局-real-符号)、[一维全局 REAL 数组元素](#一维全局-real-数组元素)和[全局结构的标量成员](#全局结构的标量成员)。源、目标符号均能解析但类型不同时，预检返回 `target_symbol_type_mismatch`。

`$planHash` 取自预检返回的 `plan_sha256`。应用时握持两份 HCP 的独占句柄，复核源目标哈希和全部计划，再备份目标配置。成功回执有全部连接回读、非目标文件核对和备份路径。重复预检会识别已存在，新计划应用返回 `unchanged`。目标连接须先登记，可在 AutoShop 正常保存，或使用下述连接命令。

### 多连接批量选行导入

用 `modbus-tcp-read` 获取两边连接序号和原始行号。批量清单中，每组指定源连接。目标二选一，既有连接用原始序号 `target_connection`，新建使用 `new_connection` 对象（例如 `{"ip":"192.0.2.35","name":"ModbusTcp_1"}`），不传既有目标哈希。两类可混排。复核每组 `connection_change`、行冲突及重复导入状态。每组选择 `rows` 或 `local`，可附上 `target_locals` 和 `target_triggers`。选填的 `expect_source_connection_sha256` 与 `expect_target_connection_sha256` 取自读取的 `connection_sha256`，用于核对连接属性。完整配置和选中行的摘要仍包含在预检计划中。

```json
{
  "schema": 1,
  "selections": [
    {"source_connection": 1, "target_connection": 1, "rows": [3, 4], "target_locals": ["3=D75", "4=D71"]},
    {"source_connection": 2, "target_connection": 2, "local": ["D81", "M177"]}
  ]
}
```

```powershell
$plan = python -B $bridge modbus-tcp-import-batch-plan --source $sourceHcp --target $targetHcp --selections "$artifacts/mbtcp-selections.json" --output "$artifacts/mbtcp-batch-plan.json" | ConvertFrom-Json
# 确认 $plan.status 为 modbus_tcp_import_ready，并复核每组的 $plan.selections。
python -B $bridge modbus-tcp-import-apply --plan-file "$artifacts/mbtcp-batch-plan.json" --expect-plan-sha256 $plan.plan_sha256 --backup-root "$artifacts/backups" --experimental
```

计划按清单和选行顺序追加，按所有目标连接检查旧记录以及本批已选行的地址范围。各组回执带连接身份、原行号、选行摘要和目标行号。任一冲突都会阻断整批。应用时只有一次目标配置写入和一份原始配置备份。重复提交已落盘的行可预检为 `already_present`。目标连接须已有，创建或修改连接使用连接计划。

### 创建连接和修改属性

`modbus-tcp-read` 返回连接原始顺序、`connection_sha256` 和 `enable_control`。写入的 `changes` 可创建空连接、修改属性或删除连接。`enable_control` 为空字符串时取消使能条件。省略新增的名称时，从计划完成后仍可用的最小后缀开始分配 `ModbusTcp_N`。CLI 的默认端口为 502，默认超时为 500 ms，超时范围为 100～10000 ms。

```json
{
  "schema": 1,
  "changes": [
    {"add": {"name": "ModbusTcp_1", "ip": "192.0.2.45", "port": 1502, "timeout_ms": 750}},
    {
      "connection": 1,
      "expect_connection_sha256": "<connection_sha256>",
      "set": {"name": "CellLink", "ip": "192.0.2.46", "port": 2502, "timeout_ms": 900, "enable_control": "M199"}
    }
  ]
}
```

```powershell
python -B $bridge modbus-tcp-connection-plan --project $targetHcp --changes "$artifacts/connection-changes.json" --output "$artifacts/connection-plan.json"
python -B $bridge modbus-tcp-connection-apply --plan-file "$artifacts/connection-plan.json" --expect-plan-sha256 $planHash --backup-root "$artifacts/backups" --experimental
```

创建使用已观察的连续连接内部编号，空连接出现在隐藏的端口 0 记录之前。计划校验重复名称和相同 IP／端口组合。修改连接属性保持其原生编号及映射。应用后可以从回执或新读取取得连接序号，再为该连接预检导入映射。`enable_control` 支持 M 位地址、唯一登记的全局 BOOL（如 `时间10`）、已编译的 BOOL 结构成员和已验的一维全局 BOOL 数组单点（如 `轴回原[19]`）。修改属性、创建连接和 `--new-connection` 导入均可指定该值。预检的 `enable_symbol` 回显解析结果。[嵌套成员示例](#嵌套-bool-触发和连接使能)

### 初始化缺失配置

AutoShop V4.12.0.3 的 Easy522 新工程正常保存时已登记 `TcpModbusConfig.cfg`，尚未添加连接时仍有零连接文件。直接用上一节的命令添加首条连接。如果文件缺失，且确认应从空配置开始，可显式使用 `--initialize-missing`。预检查明 HCP 的已知登记、文件确实缺失及整工程哈希。配置已经存在或 HCP 登记无法确认时拒绝。需要找回原有连接和映射时，应从原文件备份恢复。

```powershell
$plan = python -B $bridge modbus-tcp-connection-plan --project $targetHcp --changes "$artifacts/first-connection.json" --initialize-missing --output "$artifacts/first-connection-plan.json" | ConvertFrom-Json
if ($LASTEXITCODE -eq 0) {
    python -B $bridge modbus-tcp-connection-apply --plan-file "$artifacts/first-connection-plan.json" --expect-plan-sha256 $plan.plan_sha256 --backup-root "$artifacts/backups" --experimental
}
```

`first-connection.json` 例如 `{"schema":1,"changes":[{"add":{"ip":"192.0.2.80"}}]}`。应用仅新建配置文件，唯一备份目录记录原文件缺失、原 HCP 备份和批准计划。应用后核对整份配置和所有非目标文件，再用映射命令添加或导入首行。初始化备份中的 HCP 用于确认原登记，映射恢复命令使用后续映射修改产生的配置备份。

### 删除连接与下属映射

删除使用同一组 `modbus-tcp-connection-plan/apply`。每项按变更前的连接序号及摘要定位。`deleted_mappings` 返回被删除连接的全部映射。`reindexed_connections` 返回保留连接的原、新序号和内部 ID。内部编号顺移时保留显示名称和映射。隐藏的端口 0 记录及其映射保留。可以在同一计划删除并创建，复用已释放的默认名称。

```json
{
  "schema": 1,
  "changes": [
    {"connection": 2, "expect_connection_sha256": "<connection_sha256>", "delete": true},
    {"add": {"ip": "192.0.2.56"}}
  ]
}
```

### 修改已有寄存器映射

先用 `modbus-tcp-read` 核对连接、原始行号及 `record_sha256`。准备以下格式的变更文件，将示例摘要换成本次读取到的实际值。可以同时修改多行，重叠检查根据提交后的整张映射表进行。计划回执列出每行修改前后字段和冲突。

```json
{
  "schema": 1,
  "changes": [
    {
      "row": 8,
      "expect_record_sha256": "<record_sha256>",
      "set": {"station": 5, "remote_start": 110, "local_start": "D41", "length": 3, "cycle_ms": 125}
    }
  ]
}
```

可改字段为 `name`、`station`、`remote_start`、`local_start`、`length`、`function_code`、`retries` 及 `cycle_ms` 或 `trigger`。名称不超过六字符，编号以原始行读取结果为准。原位字段编辑保留原行顺序、连接参数和未选记录。

### 事件触发

`modbus-tcp-read` 返回事件触发条件原文及 `polling.trigger_binding`。可用裸 M 位（如 `M199`）、带十进制 0～15 位号的 D 位（如 `D430.8`）、唯一登记的全局 BOOL（如 `时间10`）、已编译的 BOOL 结构成员（如 `gOfflineIn.bEnable`）或已验的一维全局 BOOL 数组单点（如 `轴回原[1]`）。用原行号和 `record_sha256` 提交 `{"set":{"trigger":"gOfflineIn.bEnable"}}`，或用 `{"set":{"cycle_ms":1000}}` 切回周期。无效的位号、未知符号和非 BOOL 符号返回 `modbus_tcp_trigger_unresolved`。编辑其他字段时保留原触发条件。

跨工程导入默认保留事件触发条件。`--target-trigger 5=gOfflineOut.bReady` 可把已是事件模式的第 5 源行接到目标的结构成员。目标也可选设备位或登记的全局 BOOL。对周期行指定该参数会返回 `requires_event_trigger`。预检分别输出源 `polling.trigger_binding` 和 `target_trigger_binding`。设备位回传 `device_address`，命名条件核对各自的 GVT 声明与类型，结构成员另外核对 STRU 和编译地址清单。来源或目标条件无法确认时报告 `source_trigger_unresolved` 或 `target_trigger_unresolved`，具体原因看绑定的 `status`。`modbus-tcp-diff` 在原生行相同而条件绑定发生变化时返回 `trigger_bindings_changed`。运行行为以项目验证为准。

#### 嵌套 BOOL 触发和连接使能

V4.12.0.3 Easy522 可使用 `根变量.内层成员.BOOL成员`。回执中的 `member_path`、`member_bit_offset` 和 `root_width_bits` 供核对，预检冻结两侧 GVT、沿路径的 STRU 和编译分配证据。整结构或数值成员会给出具体诊断。

例如给目标新增连接时，在 `$newConnection` 对应的 JSON 中填写 `{"name":"StationLink","ip":"192.0.2.87","port":502,"enable_control":"Station.Command.Enable"}`。以下示例把第 5 行的事件改接到目标的 `Station.State.Ready`。

```powershell
python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --new-connection "$newConnection" --row 5 --target-local '5=D270' --target-trigger '5=Station.State.Ready' --output "$artifacts/mbtcp-nested-plan.json"
```

### 在已打开工程中维护映射

适用 V4.12.0.3。先按[工程登记基线](project-registration.md)取得将打开该工程的同一 AutoShop 进程的登记。打开工程后，从干净的窗口状态执行。命令按配置连接序号定位工程树中的实际连接，打开它的映射对话框，读回所有行。`editor_before` 来自实际网格，`connection` 包含对应的磁盘行摘要及分配信息。

请求沿用闭态 `schema:1` 的 `changes` 清单。修改已有行时提交 `row`、`expect_record_sha256` 和 `set`。`$configSha` 取当前 `read` 回执的 `sha256`。改为事件触发时填 `trigger`，改为循环时填 `cycle_ms`，每行填写其中一项。下面同批把第 4 行切到事件触发，第 5 行切到 360 ms 循环。

```json
{"schema":1,"changes":[
  {"row":4,"expect_record_sha256":"<ROW_4_SHA256>","set":{"trigger":"M213"}},
  {"row":5,"expect_record_sha256":"<ROW_5_SHA256>","set":{"cycle_ms":360}}
]}
```

```powershell
python -B $bridge modbus-tcp-editor-read --project $project --pid $pidValue --project-registration-baseline $registration --connection 1
python -B $bridge modbus-tcp-editor-edit --project $project --pid $pidValue --project-registration-baseline $registration --connection 1 --expect-sha256 $configSha --changes $request --dry-run
python -B $bridge modbus-tcp-editor-edit --project $project --pid $pidValue --project-registration-baseline $registration --connection 1 --expect-sha256 $configSha --changes $request --save --experimental --backup-root "$artifacts/mbtcp-editor-backups"
```

预检打开后关闭本次独占的只读映射对话框，核对磁盘未变化。显式保存先备份完整配置。切换方式时先核对 AutoShop 写入缓冲的默认条件，再设置请求的最终条件。完整缓冲一致后才按原生「确定」保存。短时占用时等待 `TcpModbusConfig.cfg` 可读，再核对整份文件和非目标文件。出现 `partial` 时，按 `phase`、`save_dispatched`、`observed_sha256` 和 `dialog_left_open` 核对实际状态。

修改功能码同样填写该行的原生摘要，例如 `"set":{"function_code":6,"length":1}`。预检使用新功能的数量、远端范围及本地映射规则。若旧数量超过新功能的上限，先在缓冲缩短数量，再切换功能码；反向扩大数量时先切换到支持该数量的功能。

在连接末尾追加时，`add` 至少填写 `local_start` 和 `remote_start`，可以指定功能码、长度、站号和轮询条件。用 `"if_exists":"skip"` 让完整匹配的既有行返回 `already_present`。追加会核对原记录和原生新增行的默认值，再把计划值填入新行。下面的请求可直接替换上方命令使用的 `$request`。

```json
{"schema":1,"changes":[
  {"add":{"function_code":3,"remote_start":570,"local_start":"D570","length":12,"station":1},"if_exists":"skip"},
  {"add":{"function_code":16,"remote_start":610,"local_start":"D610","length":12,"station":1,"trigger":"M213"},"if_exists":"skip"}
]}
```

用 `before_row` 在指定原行前插入。已有行用 `delete: true` 删除，用 `move_before` 移到指定原行前，填 `null` 可移到末尾。多项同批按一次读回的原始编号解析，预检返回每项原始行和最终行号。原生编辑器需要能核对相关行和单元格的显示。两条映射的可见值完全相同时，换序可使用闭态计划核对原生记录。

```json
{"schema":1,"changes":[
  {"row":8,"expect_record_sha256":"<ROW_8_SHA256>","move_before":7},
  {"row":2,"expect_record_sha256":"<ROW_2_SHA256>","delete":true},
  {"add":{"remote_start":570,"local_start":"D570","station":1},"before_row":5}
]}
```

### 在已打开工程中维护连接属性

V4.12.0.3 用同进程的闭态登记基线定位既有连接。`editor_before` 读取实际的 IPv4、端口、超时和使能控件。修改一条已存在的连接时，`set` 可填写 `ip`、`port`、`timeout_ms` 和 `enable_control`，使能填空字符串可清除。`$configSha` 使用读取回执的 `sha256`，`expect_connection_sha256` 使用该回执的 `connection.connection_sha256`。重名、重复端点和无效使能按闭态计划规则预检。

```json
{"schema":1,"changes":[{"connection":1,"expect_connection_sha256":"<CONNECTION_SHA256>","set":{"ip":"192.0.2.224","port":1502,"timeout_ms":1750,"enable_control":"M199"}}]}
```

```powershell
python -B $bridge modbus-tcp-editor-connection-read --project $project --pid $pidValue --project-registration-baseline $registration --connection 1
python -B $bridge modbus-tcp-editor-connection-edit --project $project --pid $pidValue --project-registration-baseline $registration --connection 1 --expect-sha256 $configSha --changes $request --dry-run
python -B $bridge modbus-tcp-editor-connection-edit --project $project --pid $pidValue --project-registration-baseline $registration --connection 1 --expect-sha256 $configSha --changes $request --save --experimental --backup-root "$artifacts/mbtcp-connection-backups"
```

树操作每次一项。创建时省略 `--connection`，使用 `{"schema":1,"changes":[{"add":{"ip":"192.0.2.226","port":1502}}]}`。改名时使用所选原连接的编号和摘要，提交 `"set":{"name":"NewLink"}`。删除时同样核对编号和摘要，提交 `"delete":true`，预检列出连带删除的映射及后继连接的编号变化。

先保存工程中的其他修改。树操作须匹配已观察的原生连接菜单。创建和改名先变化于工程树，显式保存工程后核对整份配置。删除可能在原生动作时立即写入配置，回执用 `native_delete_dispatched` 和 `native_delete_verified` 标明这一阶段，再通过 `project_save_dispatched` 标明工程保存。配置与工程镜像分别备份，保存生成的镜像摘要在 `generated_files` 中列出。

保存后核对完整配置及映射。若 AutoShop 把原样的 `EIP.dat` 复制到 `EIP.datBAK`，该文件与哈希单列在 `generated_files`。

首次工程保存若同时生成 `LoginPassowrd.dat`，回执仍为 `partial`。如果 `observed_sha256` 等于 `candidate_sha256`，先重新读取配置，核对新连接是否已落盘。需要继续维护时，可在正常保存并关闭后，用当前文件状态重建登记基线。

### 使用已绑定 D 字位的 BOOL 变量

AutoShop V4.12.0.3 Easy522 可在单点位映射、事件触发和连接使能中引用已经绑定 `D字.位` 的标量 BOOL。清单填写 GVT 变量名，AutoShop 原生配置保留该名称。例如第 1 行的 `local_start` 可填 `BridgeMapBit`，`trigger` 可填 `BridgeTriggerBit`，连接的 `enable_control` 可填 `BridgeEnableBit`。

回读同时给出变量名、原生设备地址及实际位范围。`device_bit_offset` 以 D0.0 为 0；例如 `D650.3` 对应 10403。与直接填写的同址 D 位或覆盖该位的 D 字映射会触发重叠检查。跨工程导入时在目标项目重新解析变量名，预检分别显示源、目标绑定。项目中存在同名变量时，以各自工程的绑定为准。

### BOOL 数组单点触发和使能

AutoShop V4.12.0.3 Easy522 可在事件触发的 `set.trigger`，以及连接的 `set.enable_control`、`add.enable_control` 和 `--new-connection` 清单中指定一维全局 `BOOL[n]` 的单个元素。支持自动分配的数组及已绑定 M 区的数组。先编译并关闭工程，预检分别核对各侧 GVT 和 `VarNameAndAddr.csv` 中唯一的根名、位起址及总宽。绑定回执包含 `kind: array_element`、根名、从零起算的 `array_index` 和实际位地址 `address_raw`。M 区另返回 `root_device_address` 和 `device_address`。例如根绑定 M650 时，`MbBoundBool[1]` 对应 M651。预检拒绝裸数组根、越界、变量下标和未知分配。

为目标新连接的 JSON 填入 IPv4 地址及 `"enable_control": "MbBoundBool[4]"`。导入计划可将源第 1 行改接到目标的 `MbBoundBool[6]`。目标根若绑定 M700，连接使能和事件触发分别对应 M704 和 M706。

```powershell
python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --new-connection "$newConnection" --row 1 --target-local '1=D270' --target-trigger '1=MbBoundBool[6]' --output "$artifacts/mbtcp-array-controls-plan.json"
```

核对 `connection_change.after.enable_symbol` 和 `target_trigger_binding`，再用 `modbus-tcp-import-apply` 应用。清除连接使能时，在连接修改清单中将 `set.enable_control` 设为空字符串，应用后核对原映射及触发条件。

```powershell
python -B $bridge modbus-tcp-edit-plan --project $project --connection 1 --changes "$artifacts/modbus-changes.json" --output "$artifacts/modbus-edit-plan.json"
python -B $bridge modbus-tcp-edit-apply --plan-file "$artifacts/modbus-edit-plan.json" --expect-plan-sha256 $planHash --backup-root "$artifacts/backups" --experimental
```

### 新增、删除和排序映射

同一项 `changes` 清单可包含新增、删除和移动。下例各行的序号均取写入前的读取结果。把示例摘要换成对应原行的 `record_sha256`。

```json
{
  "schema": 1,
  "changes": [
    {"row": 9, "expect_record_sha256": "<row_9_sha256>", "move_before": 7},
    {"row": 7, "expect_record_sha256": "<row_7_sha256>", "delete": true},
    {"add": {"local_start": "D41", "remote_start": 112, "length": 2}, "before_row": 10}
  ]
}
```

`move_before` 和 `before_row` 表示原始行之前的位置。原行即使也被移走或删除，该原始位置仍可定位。同一位置请求按清单顺序排列。`move_before: null` 或省略新增的 `before_row` 表示末尾。可在同一项同时传 `set` 和 `move_before`。

只需确保任务存在时，可用末尾新增的 `if_exists: "skip"`。指定连接已有一条原生字段完全相同的映射时，返回 `already_present`。同起址异配或其他目标范围冲突仍会阻止写入。以下示例以站号 1、1000 ms 循环为例，按 0 基保持寄存器起址映射 12 字。PLC 接收和发送区按实际工程指定连续的起址。

```json
{
  "schema": 1,
  "changes": [
    {"if_exists":"skip","add":{"name":"CncRx","station":1,"function_code":3,"remote_start":570,"local_start":"D570","length":12,"cycle_ms":1000}},
    {"if_exists":"skip","add":{"name":"CncTx","station":1,"function_code":16,"remote_start":610,"local_start":"D610","length":12,"cycle_ms":1000}}
  ]
}
```

新增及跨工程导入的预检给出 `direction`、站号、功能码、远端起址、本地范围、长度及循环或触发。先以 `modbus-tcp-read` 确认目标连接序号，按 `modbus-tcp-edit-plan/apply` 写入。重新预检后应用同一清单，全为已存在时不生成新备份。

新增普通 D 寄存器映射至少给出本地和远端起址。省略其他设置时采用已观察的 AutoShop 默认值，包括站号 255、功能码 03、长度 1、循环 1000 ms、重发 1 次、名称 `slave`。新增或修改按最终表检查重叠。删除及移动按原行校验，移动保留原记录负载。计划列明新增行位置、删除原行和移动前后序号，成功后以实际回读核对最终轮询顺序。

### M 位映射

`local_range` 返回地址区、起止位置和单位。M 位与 D 寄存器分别计算范围。例如 FC15 的 `M170`、长度 4 占用 M170～M173。FC01 和 FC02 的最大长度是 2000 位，FC05 必须是 1 位，FC15 的最大长度是 1968 位。按原始行号选行导入的命令与寄存器相同。用 `add` 新建 M 位映射时显式给出位功能码。

```json
{
  "schema": 1,
  "changes": [
    {"add": {"local_start": "M170", "remote_start": 310, "function_code": 15, "length": 4}}
  ]
}
```

### 全局 BOOL 符号

单个位映射可将 `local_start` 设为唯一登记的全局 BOOL 名称，例如 `时间11`。使用位功能码及 `length: 1`。对没有显式设备地址的变量，Bridge 依据已观察的 GVT 位地址分配区返回 `local_range`，并在 `local_symbol` 中提供声明及原生地址。已识别的显式 M 位地址按 M 区比较。导入保留原生名称，在源和目标项目分别解析符号，按目标地址判断冲突。对同一原生映射，差异回执可报告绑定变化。

按下面的命令筛选映射名称，或将返回的原始行号传给 `modbus-tcp-import-plan`。

```powershell
python -B $bridge modbus-tcp-read --project $sourceHcp --connection 1 --local 时间11
```

符号计划记录并复核所读登记 GVT 的 SHA-256。执行期间保持 HCP 和 GVT 文件句柄。位功能码及连接使能要求 BOOL，缺失或重名的符号、类型不符和无法确认的映射地址停止写入。

### 一维全局 BOOL 数组位映射

AutoShop V4.12.0.3 Easy522 中，已编译、未绑定软元件的一维全局 `BOOL[n]` 可作 Modbus 本地位映射。用根名 `轴回原` 配合 `length:8`，从下标 0 起映射前 8 位。用 `轴回原[19]` 映射单点，`length` 填 1。范围须在数组总长度及功能码限制内。带下标的连续多位请求会被预检拒绝。

先正常编译并关闭工程。Bridge 核对 GVT 和 `VarNameAndAddr.csv` 中唯一的根名、位起址及总宽。`local_symbol.array_base_address_raw` 显示数组基址，`address_raw` 显示实际映射起点，`local_range` 显示整个区间。计划分别冻结两侧分配，目标换下标时重新核对重叠。

```powershell
python -B $bridge modbus-tcp-read --project $sourceHcp --connection 2 --local '轴回原' --local '轴回原[19]'
python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 2 --target-connection 2 --row 1 --row 2 --target-local '2=轴回原[18]' --output "$artifacts/mbtcp-bool-array-plan.json"
```

示例使用 FC15 写 8 位和 FC02 读 1 位。新增和编辑时在 `add.local_start` 或 `set.local_start` 填入同样的文本，并传入相应 `length`。预检、应用和重开回读沿用 `modbus-tcp-edit-plan/apply`。单个元素也可用于[事件触发与连接使能](#bool-数组单点触发和使能)。显式 M 区绑定的本地映射见[已绑定软元件的一维全局数组](#已绑定软元件的一维全局数组)。

### 全局 INT 和 DINT 符号

寄存器映射可把 `local_start` 设为已登记的普通全局 INT 或 DINT 符号。INT 的 `length` 为 1，DINT 为 2，功能码须接受该宽度。`local_symbol` 和导入预检中的 `target_local_symbol` 返回 `width_bits`、`register_count` 及声明位置。自动分配的变量以 GVT 位区间报告完整占用，具备可识别 D 地址绑定的变量按 D 区寄存器范围比较。导入仍保存符号名，冲突按目标工程的解析判断。

```json
{
  "schema": 1,
  "changes": [
    {"add": {"local_start": "MbRegIntProbe", "length": 1, "remote_start": 20, "function_code": 3}},
    {"add": {"local_start": "MbRegDintProbe", "length": 2, "remote_start": 21, "function_code": 4}}
  ]
}
```

用该清单预检并应用已有的 `modbus-tcp-edit-plan/apply`。连续寄存器也可使用[已分配的一维 INT／DINT 数组](#一维全局-int-和-dint-数组映射)。

### 一维全局 INT 和 DINT 数组映射

AutoShop V4.12.0.3 Easy522 中，已编译且未绑定软元件的一维全局 `INT[n]`、`DINT[n]` 可用于 Modbus TCP 寄存器映射。填根名时，从数组第 0 项开始，`length` 按 16 位寄存器计数。例如 `INT[12]` 可映射前 6 寄存器，`DINT[6]` 可从根名映射前 3 寄存器。填从零起算的元素下标时，INT 元素占 1 寄存器，DINT 元素占 2 寄存器。预检限制数组总容量、下标和功能码数量。

先正常编译并关闭工程。Bridge 核对 GVT 与 `VarNameAndAddr.csv` 中唯一的数组根名、位起址和总宽。`local_symbol` 中的 `array_base_address_raw` 是数组根的位地址，`address_raw` 是本次映射起点，`register_count` 是本次传输的寄存器数。`local_range` 用 GVT 位区间覆盖整个传输，跨工程按目标数组实际分配核对重叠。

```powershell
python -B $bridge modbus-tcp-read --project $sourceHcp --connection 1 --local 'MbIntArrayProbe' --local 'MbDintArrayProbe[2]'
python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --target-connection 1 --row 5 --row 9 --target-local '5=MbPeerIntArray' --target-local '9=MbPeerDintArray[4]' --output "$artifacts/mbtcp-register-array-plan.json"
```

新增或修改时，把根名或带下标名称写入 `add.local_start` 或 `set.local_start`，并指定 `length`。按 `modbus-tcp-edit-plan/apply` 预检、写入、重开核对。显式 D 区绑定另见[已绑定软元件的一维全局数组](#已绑定软元件的一维全局数组)。

### 全局 REAL 符号

已登记的普通全局 REAL 以完整的两个寄存器映射。回执按 32 位报告该变量的实际分配范围。跨工程导入同名 REAL 时按目标工程地址计算重叠。目标同名声明为 DINT 时会报告类型冲突，即使宽度都为 32 位。

```json
{
  "schema": 1,
  "changes": [
    {"add": {"local_start": "MbRegRealProbe", "length": 2, "remote_start": 120, "function_code": 4}}
  ]
}
```

### 一维全局 REAL 数组元素

使用从零开始的整数下标，例如 `MbRealArrayProbe[0]`。工程登记的 GVT 中需要有同名一维 REAL 数组及已编译的分配地址。单个元素占两个寄存器。回执记录 `array_type`、`array_length`、`array_index` 和元素的 GVT 位范围。跨工程预检读取两边各自的数组定义，按目标基址和下标计算整个元素范围。下标超出目标长度时，`target_local_symbol.status` 返回 `array_index_out_of_range`。

```powershell
python -B $bridge modbus-tcp-read --project $sourceHcp --connection 1 --local 'MbRealArrayProbe[0]' --local 'MbRealArrayProbe[1]'
python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --target-connection 1 --row 1 --row 8 --output "$artifacts/mbtcp-array-plan.json"
```

示例行号取自验收工程。编辑已有行时，在本次 `changes` 的 `set.local_start` 中填完整带下标的名称。显式 D 区绑定另见[已绑定软元件的一维全局数组](#已绑定软元件的一维全局数组)。二维固定下标见[二维全局数组元素](#二维全局数组元素)。

### 二维全局数组元素

在 Easy522 上先正常编译。二维全局数组使用 `名称[行,列]`，行列都从零开始，列下标先递增。解析器核对原生维数、根位址和编译清单总位宽，再对两维分别做越界检查。回执的 `array_dimensions` 和 `array_index` 给出维数和输入坐标。

实测 `RetentionRealMatrix[1,0]` 在根绑定 D2850 的 `REAL[2,3]` 中映射 D2856～D2857，`MatrixBoolProbe[1,1]` 在根绑定 M740 的 `BOOL[2,3]` 中映射 M744。同一 BOOL 矩阵中的 `MatrixBoolProbe[1,0]` 可用作事件触发，地址为 M743。

文件和编辑器清单的 `local_start` 或 `trigger` 填准确操作数。修改连接使能时，在连接清单的 `set.enable_control` 填 `MatrixBoolProbe[1,2]`，预检与回读显示 M745。跨工程导入使用 `--target-local '1=BoundRealShape[1,1]'` 和 `--target-trigger '1=BoundBoolShape[0,3]'` 选择目标元素。用 `--new-connection` 同批新建连接时，可在清单为 `enable_control` 指定目标数组元素。目标根址、两维和实际占用均独立核对。带下标的映射按完整单元素传输，数值按寄存器计，BOOL 按一位计。与同一物理区间的字面地址仍按重叠阻断。

### 结构体中的数值数组

在 Easy522 上，以 `全局变量.成员[行,列]` 指定结构体中的二维数值数组元素，例如 `MoveWatchStruct.Samples[1,1]`。当 `Samples` 为 `INT[2,3]` 时，这条映射的 `length` 为 1 字，回执中的根位址、总位宽、数组原始偏移及元素偏移可用于复核。先编译工程，再按两种模式的 Modbus 映射入口预检。文件直改和跨工程导入会核对注册的结构体定义与编译后的全局变量分配，写入后完整回读。

已核对原生地址表中的 DINT、REAL 二维元素。两者的单元素映射均为两个寄存器，例如 `MoveWatchStruct.LongGrid[1,0]` 和 `MoveWatchStruct.RealGrid[1,1]`。

### 结构体中的 BOOL 数组

在 Easy522 已编译的全局结构体中，用 `MoveWatchStruct.FlagVector[2]` 或 `MoveWatchStruct.FlagGrid[1,1]` 指定一位，适用于位映射、事件触发和连接使能。结构体 BOOL 数组从字边界开始，元素按位连续，后继成员在数组占用的整字范围之后分配。映射只计声明中的有效元素。`BOOL[2,3]` 的根名可映射最多六位，带下标的单元素映射使用 `length: 1`。

映射清单的 `set.local_start` 或 `set.trigger` 以及连接清单的 `set.enable_control` 使用完整成员路径。跨工程按目标定义重算，`--target-local` 和 `--target-trigger` 写目标元素；新建连接清单的 `enable_control` 也写目标元素。预检返回下标和位地址，越界及宽度不符会阻断写入。

### 保持区的全局结构体

Easy522 中未绑定软元件的保持区结构体也可使用以上成员路径。例如把 `RetentionMixedStruct.RealGrid[1,1]` 映射为两个寄存器，使用 `RetentionMixedStruct.FlagGrid[0,2]` 作为事件条件。先在 AutoShop 编译，Bridge 同时核对原生保持标记、保持区位地址、结构定义和编译地址表的完整根位宽。修改保持属性后应重新编译，再执行预检。回执同时出现 `status: resolved` 和 `retention: true` 时，已确认这条保持区成员路径的分配。

### 保持区的独立全局变量

Easy522 的未绑定保持变量可直接用全局名称或数组下标。`RetentionWordArray` 可映射数组开头的连续寄存器，`RetentionBitArray[4]` 映射一位，`RetentionRealMatrix[1,1]` 和 `MBRetainRealVector[2]` 各映射两个寄存器。BOOL 标量和 BOOL 数组单点也可用作触发或连接使能。预检按原生保持标记和已编译的完整变量范围校验，在 `local_symbol`、`trigger_binding` 和 `enable_symbol` 返回已确认的位址。新建或改动保持标记、类型或尺寸后，先重新编译再操作配置。跨工程按目标工程的实际地址表和维数重新计算。

### 一维 REAL 数组根名首段

AutoShop V4.12.0.3 Easy522 中，已编译且未绑定软元件的一维全局 `REAL[n]`、结构内一维 REAL 数组可用根名映射首段。`length` 按 16 位寄存器计数。`MbRealSpanProbe` 可映射前 5 个寄存器，`stLLMParam1.wpZComp` 可映射前 3 个寄存器。带下标时使用单元素的 2 个寄存器。

先编译并关闭工程。预检冻结 GVT 和 `VarNameAndAddr.csv`，结构内数组还核对 STRU 成员顺序和偏移。`local_range` 按 GVT 位区间返回整段。`local_symbol.array_base_address_raw` 是数组根位地址，结构内数组的 `root_address_raw` 是结构体根位地址。

```powershell
python -B $bridge modbus-tcp-read --project $sourceHcp --connection 1 --local 'MbRealSpanProbe' --local 'stLLMParam1.wpZComp'
python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --target-connection 1 --row 5 --row 9 --target-local '5=MbPeerRealSpanProbe' --target-local '9=stLLMParam2.wpZComp' --output "$artifacts/mbtcp-real-prefix-plan.json"
```

新增或修改时，在 `add.local_start` 或 `set.local_start` 指定数组名称并提供 `length`，使用 `modbus-tcp-edit-plan/apply`。源和目标各自核对总容量，超过数组长度会返回 `array_range_out_of_bounds`。全局数组显式绑定 D 区的范围见下节。结构内显式绑定仍需原生样本。二维数值成员见[结构体中的数值数组](#结构体中的数值数组)。

### 已绑定软元件的一维全局数组

AutoShop V4.12.0.3 Easy522 的 Modbus TCP 本地映射支持已绑定 D 区的一维 `INT`、`DINT`、`REAL` 全局数组，以及已绑定 M 区的一维 `BOOL` 全局数组。先编译并关闭工程，Bridge 核对 GVT、地址清单以及整个数组的物理地址范围。根名从下标 0 起映射首段。指定下标时映射一个完整元素。D 区 `length` 按寄存器，M 区按位。

例如 `MbBoundDint[2]` 的根在 `D6520` 时，该元素使用 `D6524`～`D6525`。`local_symbol` 返回 `root_device_address` 和实际起点 `device_address`。`local_range` 返回整个 D 或 M 区间，预检会识别与字面地址之间的重叠。跨工程导入按目标根地址与目标下标核对，可用 `--target-local` 切换到目标数组元素或同区字面地址。

```powershell
python -B $bridge modbus-tcp-read --project $sourceHcp --connection 1 --local 'MbBoundInt' --local 'MbBoundBool[7]'
python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --target-connection 1 --row 2 --row 5 --target-local '2=MbBoundDint[1]' --target-local '5=MbBoundBool[6]' --output "$artifacts/mbtcp-device-array-plan.json"
```

用 `modbus-tcp-edit-plan/apply` 在 `add.local_start` 或 `set.local_start` 填数组名称。M 区 BOOL 数组的单个元素也可作[事件触发与连接使能](#bool-数组单点触发和使能)。多维数组及其他设备区仍待验收。

### 全局结构的标量成员

使用 `全局变量.成员` 的完整名称。现有布局覆盖一层全局结构及 BOOL、INT、DINT、REAL 标量。INT 映射一个寄存器，DINT 和 REAL 各两个，BOOL 使用单点位功能。读取回执给出 `structure_file`、`member_bit_offset`、`root_address_raw`、`root_width_bits` 与 `local_range`。工程应先正常编译并关闭，预检要求 `VarNameAndAddr.csv` 中根变量的基址和总宽与 GVT 和 STRU 一致。跨工程应用逐个重新确认源、目标绑定及依赖哈希。

```powershell
python -B $bridge modbus-tcp-read --project $sourceHcp --local 'gOfflineIn.iCommand' --local 'gOfflineIn.diTimeout'
python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --target-connection 1 --local 'gOfflineIn.iCommand' --local 'gOfflineIn.diTimeout' --output "$artifacts/mbtcp-members-plan.json"
```

新增和改行可把同样的完整路径写进 `add.local_start` 或 `set.local_start`。单点 BOOL 例为 FC15 `gOfflineIn.bEnable` 和 FC02 `gOfflineOut.bReady`，长度均为 1。REAL 例为 FC16 `stTrayParam1.rYSafePos`，长度为 2。AutoShop V4.12.0.3 Easy522 的已识别扩展 GVT 分配区间要求同时核对编译地址清单中的唯一名称、起址和总宽。根分配、总宽不符或遇到未知成员布局时，预检给出相应诊断。

在 AutoShop V4.12.0.3 Easy522 中，根已绑定到 D 区的平面全 INT 结构也可按成员映射。`local_symbol.root_device_address` 为根地址，`local_symbol.device_address` 为实际成员地址。编译清单、GVT 和结构总宽须一致。比如根 `gCncYRx` 在 D650 时，`gCncYRx.Word02` 映射到 D651。`local_range` 按 D 寄存器表示，预检会识别与其他 D 区寄存器或位映射的重叠。

### 命名结构数组成员映射

AutoShop V4.12.0.3 Easy522 可用已编译的一维、二维 GVT 结构数组成员做映射、事件触发和连接使能。根数组下标从零起算，二维写 `[行,列]`，列先递增。成员可跨普通嵌套结构，也可带基本类型数组下标，例如 `Station[1,0].Child.Flags[1,1]`。已绑定 D 区的数组按物理字位检查重叠，未绑定数组按编译分配的保持区或非保持区核对。

结构体内部的命名结构数组也可按完整路径解析。例如 `Station.Channels[1,0].Ready` 是 BOOL 单点，`Station.Channels[1,0].Values` 可从基本类型数组开头映射连续寄存器，`Station.Channels[1,0].Values[2]` 指一个完整元素。每层命名结构数组必须给出符合其维数的下标。`structure_array_segments` 回显内层路径、坐标、维数、元素位宽及相对结构根的位偏移。映射用 `set.local_start`，逐行触发用 `set.trigger`，连接使能用 `set.enable_control`。变更声明或地址后，先重新编译再生成配置计划。

```powershell
python -B $bridge modbus-tcp-read --project $project --connection 1 --local "Station[1,0].Child.Flags[1,1]"
```

关闭工程后用正常映射和连接属性预检。编辑器分别预检并显式保存。映射中 `set.local_start` 指数值字段、位字段或成员数组中的元素。`set.trigger` 和连接 `set.enable_control` 使用 BOOL 单点。CLI 回读的 `root_array_index` 反映根元素下标，`array_index` 反映末级成员数组下标。`root_element_bit_offset` 是根元素相对整个数组的位偏移，`member_bit_offset` 是当前操作数相对整个数组的位偏移。

跨工程迁移用 `--local` 选取源路径，目标名称或下标不同时用 `--target-local` 改写。目标连接使能在连接清单中设置，逐行触发可用 `--target-trigger` 改写。Bridge 检查两侧已编译根的地址和完整位宽，并按目标声明、目标数组维数及下标重新计算地址。源数组和目标数组的名称、元素间距和保持属性可不同。可复用的操作数是结构数组的成员或末级基本类型数组元素。

### D 区绑定结构体的混合成员

在 V4.12.0.3 Easy522 中，先为结构根绑定 D 区、执行 F7，再关闭工程检查。`modbus-tcp-read` 用原生 GVT、STRU 和本次 `VarNameAndAddr.csv` 核对结构根的总位宽及分配位置。数值字段和数组元素返回实际的 D 寄存器范围，BOOL 字段和元素返回 `D字.位` 以及物理位范围。可引用嵌套路径，例如 D720 的测试结构中 `MoveWatchStruct.Child.Counter` 占 D731～D732，`MoveWatchStruct.Child.Flags[1,1]` 对应 D730.4。整字 D730 的映射与该位相交，预检会报告重叠。事件触发和连接使能可引用结构中的 BOOL 单点。跨工程使用目标根的实际绑定、成员偏移和编译分配。

### 嵌套结构成员与结构内 REAL 数组

AutoShop V4.12.0.3 Easy522 中，闭态可读取和写入未绑定软元件的已分配结构路径，例如 `stVCComp.pos2.y` 和 `stLLMParam1.wpZComp[1]`。示例均为 FC16，REAL 占两个寄存器。数组下标为从零开始的整数。先正常编译，让 GVT 根地址与 `VarNameAndAddr.csv` 中的名称、起址及总位宽一致。预检根据已登记的结构定义计算成员偏移，冻结根、子结构和编译地址文件。`member_bit_offset` 为实际元素相对结构根的位偏移，`array_base_bit_offset` 为完整数组相对结构根的位偏移。

```powershell
python -B $bridge modbus-tcp-read --project $sourceHcp --connection 1 --local 'stVCComp.pos2.y' --local 'stLLMParam1.wpZComp[1]'
python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 1 --target-connection 1 --row 5 --row 9 --target-local '5=stVCComp.pos1.y' --target-local '9=stLLMParam2.wpZComp[2]' --output "$artifacts/mbtcp-nested-plan.json"
```

以原始行号和记录摘要预检修改已有行，将路径写入 `set.local_start`，按元素宽度设置 `set.length`。导入预检按目标的实际分配检查两个寄存器的完整范围，再沿用 `modbus-tcp-import-apply`。一维 `REAL[n]` 成员也可[用数组根名映射首段](#一维-real-数组根名首段)。复杂结构的设备地址绑定、事件触发与连接使能需要单独的原生样本。

### D 区位映射

D 区位功能支持裸地址和 `D字号.位号`，位号为十进制 0～15。`local_range` 使用 D 区内从零起算的位偏移，长度单位为位。FC15 `D430.8` 长度 16 覆盖 `D430.8`～`D431.7`，相对位偏移为 6888～6903。它会与 D431 寄存器映射发生冲突。寄存器功能使用裸 D 地址，其 `local_range` 按寄存器显示。预检也会核对绑定到 D 区的符号。

```powershell
python -B $bridge modbus-tcp-read --project $sourceHcp --connection 2 --local D430.8 --local D433.15
python -B $bridge modbus-tcp-import-plan --source $sourceHcp --target $targetHcp --source-connection 2 --target-connection 2 --local D430.8 --local D433.15 --output "$artifacts/mbtcp-d-bits-plan.json"
```

也可在 `modbus-tcp-edit-plan` 中用 `set.local_start` 改已有行，用 `add.local_start` 新增映射，或在导入预检中提供 `--target-local 1=D450.8`。AutoShop V4.12.0.3 Easy522 的原生样本覆盖 FC15 `D430.8` 和 FC02 `D433.15`，长度各 16 位。

### 导入前核对来源与目标

批量导入的 schema 1 清单可在顶层成对填写 expect_source_review_sha256 和 expect_target_review_sha256，分别取自两侧 modbus-tcp-review 的 review_sha256。摘要覆盖工程身份、登记、完整配置和已读取的符号依赖，与导出行筛选无关。预检和执行均重新核验。任一侧过期时重新审查，勿直接替换摘要。

--target-local 可显式指定 D 寄存器与独立 INT、DINT 或 REAL 全局标量之间的全宽映射迁移。INT 占一个寄存器，DINT 与 REAL 各占两个。迁移只改映射，不转换寄存器内容。该组合未推广至成员、数组和其他标量。

### 从备份恢复配置

删除或换序后可按原始行号显式指定 `--row-pair 当前行=备份行` 替换，或用 `--insert-row 当前锚点=备份行` 在锚点前找回记录，末尾用 `end`。这些参数可重复，不能和 `--row` 混用。先用相同的连接、备份链及当前摘要预览，核对选中项和非目标行后把 candidate_sha256 传给 `--expect-candidate-sha256`。例如将当前首行替换为备份首行，同时追加备份第二行。

```powershell
python -B $bridge modbus-tcp-restore --project $project --backup $latest --prior-backup $previous --expect-current-sha256 $configHash --connection 1 --row-pair 1=1 --insert-row end=2 --preview
```

跨多次修改时，`--backup` 指向最近备份，再按从新到旧的顺序重复 `--prior-backup`，核对同一路径和每一步的前后哈希。先用 `--preview` 检查 `difference`，预览不创建备份。以下只恢复第 1 条可见连接的第 1 行。行号从 1 开始，按槽位恢复，映射行数须一致。可以重复指定不同的 `--row`。省略行号恢复该连接整张映射表，省略连接和行号恢复整份配置。分项恢复要求连接原生属性不变。

```powershell
python -B $bridge modbus-tcp-restore --project $project --backup $latest --prior-backup $previous --expect-current-sha256 $configHash --connection 1 --row 1 --preview
python -B $bridge modbus-tcp-restore --project $project --backup $latest --prior-backup $previous --expect-current-sha256 $configHash --connection 1 --row 1 --backup-root "$artifacts/row-recovery" --experimental
```

`$backup` 取自实际导入、编辑或恢复回执的 `backup` 路径，`$configHash` 取自本次闭态读取的 `config_sha256`。恢复只对同一项目和备份记录的修改前或修改后状态生效。已经恢复时返回 `unchanged`，其他后续修改会被拒绝。真实恢复前另建唯一备份，并完整回读。

```powershell
python -B $bridge modbus-tcp-restore --project $project --backup $backup --expect-current-sha256 $configHash --backup-root "$artifacts/recovery-backups" --experimental
```
