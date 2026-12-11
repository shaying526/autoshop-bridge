---
name: autoshop-bridge
description: Read and modify AutoShop PLC projects using bundled scripts. Use for ST program bodies, ST-backed FB/FC, supported variables and structures, project queries, backups, editor synchronization, LD inspection and guarded ladder edits, and offline Modbus TCP mapping inspection and import.
---

## 查看 AutoShop 会话

使用 `project-session-read --project <完整 HCP 路径>` 查询目标工程的窗口、标签、未保存内容及阻断提示。按实际结果定位会话，再使用对应操作命令。字段和返回码见[会话诊断](references/environment.md#会话诊断)。

需要关开整个工程时，先告知用户准确 HCP 和本次步骤，取得明确许可，再用 `project-lifecycle` 的 `close`、`open` 或 `reopen`。同一任务许可内可复用授权记录，每次动作前重新读取窗口快照。遇未保存内容、未知提示或部分完成时，保留现场和回执。文件直改与重开确认按[授权关开工程](references/project-registration.md#授权关开工程)执行。

## 跨工程导入已登记对象

两工程保存关闭且同型号时，可用 `offline-import-plan` 选择 LiteST FB、LD FB、结构体或普通子程序。预检沿声明和已识别的调用收集依赖。检查 `embedded_bindings` 中的 EXECUTE 引用及位置，`instances` 中的全局 FB 实例，以及 `dependencies` 中 LD FB 的本地实例调用。解决同名冲突或缺失依赖后，再用 `offline-import-apply` 写入目标，重开核对工程树和编译。[用法和支持范围](references/capabilities.md#跨工程导入-fb-和结构体)

## 接入项目 FB 调用

`ladder-network-plan/apply` 的 `insert_project_call` 可用闭态文件或编辑器模式在独立 LD 空网接入两入三出 LD 型 FB 或一入一出 BOOL LiteST FB。显式指定同工程的已登记类型、既有全局实例和完整命名引脚。编辑器先核对缓冲及剪贴板恢复，再显式保存。用独立读取脚本的 `--section project-calls` 核对实际调用及上游触点，再重开编译。[命令与适用范围](references/ladder-writing.md#在空网接入项目-ld-型-fb)

在 V4.12.0.3 Easy522 的 LD FB 内，也可接入一入一出 BOOL LiteST FB。先用 `editor-variables` 或离线声明流程建立本地 `VAR`，再选择文件或编辑器模式接线。已有调用可用 `set_project_call_pin` 按引脚原名及旧值改接。[编辑器声明](references/data-editing.md#在-ld-fb-的编辑器中新增本地实例) · [本地实例接线](references/ladder-writing.md#在-ld-fb-内接入本地实例调用) · [引脚改接](references/ladder-writing.md#原位改项目-fb-引脚)

已有调用可用 `set_project_call_pin` 修改指定引脚。在文件或编辑器模式都要提供当前图元 ID、原实参与新值。编辑器先验证缓冲，再显式保存和回读。[原位改引脚](references/ladder-writing.md#原位改项目-fb-引脚)

V4.12.0.3 的 `insert_network` 可在已识别的独立 LD 和梯形图 FB 中插入带标题的空网。若顺移 EXECUTE，闭态会配对写入原生梯形图和 HCP。编辑器计划回显 `selected_insert` 或 `selected_tail` 时用 `--save`，结果返回登记回执时关闭工程后确认。[指定位置插入](references/ladder-writing.md#在指定网络前后插入空网)

已有 MAIN、普通 LD 和 LD 型 FB 网络可用 `set_network_title` 按原网络号及标题原位改名。含 EXECUTE 的普通 LD 和 LD FB 可核对可见网号及原生对话框的旧标题，执行 `--save` 后完整回读原图和 EXECUTE 子登记。[标题修改](references/ladder-writing.md#修改已有网络标题)

`move_network` 和 `copy_network` 可在同一份 6.2 梯形图内按原网络号移动或复制已识别的整网。移动 EXECUTE 保留原引用，复制已识别的单 EXECUTE 网分配独立引用。预检列出执行顺序和受影响的 HCP 坐标。[网络换序和复制](references/ladder-writing.md#移动或复制已有网络)

跨对象复制时，`copy_network` 中填写 `source_program`，`--program` 指定目标。可复制普通串联网、两支并联触点接普通线圈的网络及已识别的单 EXECUTE 网。`operand_map` 替换图元操作数，EXECUTE 正文按原文复制。跨工程时增填已关闭源工程的绝对 HCP 路径 `source_project`。[跨对象复制](references/ladder-writing.md#同工程跨对象复制普通网络) · [跨工程复制](references/ladder-writing.md#跨工程复制网络)

编辑器显式 `--save` 后校验完整原生图。若返回登记回执，正常关闭工程后确认 HCP，以保存回执中的引用为准。[编辑器整网操作](references/ladder-writing.md#移动或复制已有网络)

`delete` 以原网号指定连续范围。V4.12.0.3 的 6.2 梯形图可用 `include_logic: true` 预览并删除已识别的执行网、首网和末网。普通 LD 或梯形图 FB 的 EXECUTE 被删除或顺移时，闭态核对原生图与 HCP，并可配对恢复。编辑器用 `--save` 保存，在授权内正常关闭后用 `ladder-network-execute-confirm` 回读登记。[含执行逻辑的删网](references/ladder-writing.md#删除含执行逻辑的网络)

删除连续空网或仅有标题注释的网络用 `delete`，按原编号给 `first` 和 `last`。V4.12.0.3 编辑器模式逐网核对缓冲，再显式保存。[删除网络](references/ladder-writing.md#删除空网络或注释网络)

## 维护软元件注释

工程保存并关闭后，用 `device-comments-read --project <HCP>` 读取软元件表，可用 `--address X10` 或 `--address D570` 精确筛选。V4.12.0.3 Easy522 的普通 D、M 地址和八进制 X、Y 地址可批量新增、改写或清空注释。按回读的旧值预检，再用计划 SHA-256 应用，回执给出唯一备份及完整磁盘核对结果。[软元件注释](references/data-editing.md#软元件注释)

工程已打开时，可用 `device-comments-editor-read` 按地址核对原生软元件表。用同一 JSON 请求执行 `device-comments-editor-edit --dry-run` 预检，再显式 `--save`。编辑器需要同进程的登记基线和当前 `VarList.gdt` 哈希。[编辑器软元件注释](references/data-editing.md#在编辑器中维护软元件注释)

## 读取和导入 Modbus TCP 映射

配置交接用 `modbus-tcp-review` 生成保留原行号和摘要的 CSV，并获取整份配置的绑定、范围与轮询审查结果。[审查清单](references/capabilities.md#导出配置审查清单)

复用工位映射可在导入中指定 `--transform`，或为批量清单各组设置 `transform`。预检核对变换后的站号和地址范围。[工位模板](references/capabilities.md#用工位模板复用映射)

目标需要新连接时，用 `modbus-tcp-import-plan --new-connection` 同时预检连接和选中映射，再用 `modbus-tcp-import-apply` 一次写入。审阅 `connection_change`、映射目标及冲突回执。[新建并导入](references/capabilities.md#一次新建目标连接并导入映射)

工程保存关闭后，用 `modbus-tcp-read` 或 `modbus-tcp-diff` 确认连接和本地地址。`modbus-tcp-import-plan` 可在源连接内用 `--local` 按唯一的本地操作数选行，重复命中时按回执中的原始 `--row` 明确选择。导入符号时核对目标工程的类型、完整宽度和分配地址。用 `modbus-tcp-connection-plan/apply` 维护连接，用 `modbus-tcp-edit-plan/apply` 维护现有映射。通过预检再应用，重开核对并离线编译。恢复时使用本次写入的唯一备份和当前配置摘要。[命令及支持范围](references/capabilities.md#modbus-tcp-配置)

对已打开的 V4.12.0.3 工程，用 `modbus-tcp-editor-read` 读取指定连接的实际映射网格。按读回的整文件与行摘要，用 `modbus-tcp-editor-edit --dry-run` 预检，用 `--save` 显式保存并核对磁盘。已有行可修改 `function_code`，也可用 `trigger` 或 `cycle_ms` 切换轮询方式。需要同一进程的工程登记基线。[打开态映射](references/capabilities.md#在已打开工程中维护映射)

打开态的 IPv4、端口、超时和使能控制元件用 `modbus-tcp-editor-connection-read/edit`。读取连接属性后，按整文件与连接摘要预检，显式保存前会备份并核对缓冲。[打开态连接属性](references/capabilities.md#在已打开工程中维护连接属性)

评审两个版本时，查看 `parameter_changes` 和 `mapping_changes` 的前后值。行配对要求本地操作数在两边都唯一，重复候选由 `ambiguous_local_operands` 列出。

选行导入时可用 `--target-local 源行号=目标操作数` 调整同一 D 或 M 区内的地址，或选择目标工程中类型相同的变量。用读取时的原始源行号，预检按目标完整范围检查冲突。

跨多个连接时用 `modbus-tcp-import-batch-plan --selections <JSON>` 明确每组源和目标。复核各组和整批的新增、已有及冲突，再用同一个 `modbus-tcp-import-apply` 应用。冲突会阻止整个配置写入。

V4.12.0.3 Easy522 若 HCP 已有 Modbus TCP 登记但配置文件缺失，在确认应从空配置开始后，可用 `modbus-tcp-connection-plan --initialize-missing` 预检创建首条连接。现有零连接配置用普通连接预检。若需要找回原有映射，应使用原配置备份。[首份配置用法](references/capabilities.md#初始化缺失配置)

事件触发可用 M 位、显式 D 位、已识别的全局 BOOL、结构成员或一维全局 BOOL 数组单点。读取看 `polling.trigger_binding`，用 `--target-trigger 源行号=目标操作数` 显式改接目标，预检同时核对 `target_trigger_binding`。V4.12.0.3 Easy522 的事件触发和连接使能均支持已编译的嵌套 BOOL 成员。[嵌套成员用法](references/capabilities.md#嵌套-bool-触发和连接使能)

一层全局结构的标量成员使用完整名称，如 `Station.Command`。预检需读取登记 GVT、STRU 和正常编译生成的地址清单。成员回执含根地址、偏移和映射范围。[结构成员示例](references/capabilities.md#全局结构的标量成员)

D 区映射的长度单位由功能码决定。位功能从所填 D 寄存器的第 0 位开始，预检会检查与 D 区寄存器映射的交叠。[D 区位映射](references/capabilities.md#d-区位映射)

## 在已打开的 AutoShop 中创建对象

V4.12.0.3 可用 `object-plan` 和 `object-create` 自动打开对应的新建菜单，创建普通 LiteST 子程序、LiteST FB 或带初始成员的结构体。先确认工程、PID、清洁状态与登记基线。创建回执中的缓冲／原生回读、工程登记和编译分别核对。关闭工程及重新打开仍需本次任务授权。用法见[编辑器对象创建](references/capabilities.md#编辑器对象创建)。

## 关闭工程创建 LiteST 子程序

V4.12.0.3 使用 `offline-st-plan` 和 `offline-st-create` 创建空白或带 UTF-8 初始正文的子程序。传入 `SBR_` 后缀，确认回执中的实际名称、登记、备份及落盘状态。空白对象可以继续通过现有文件流程写正文。见[离线创建用法](references/offline-editing.md#关闭工程新建-litest-子程序)。

普通空白 LD 子程序可在闭态用 `offline-ld-plan/create`，或在已打开工程用 `object-plan --kind ld-subprogram` 和 `object-create`。闭态计划可传 `--execute-source-file` 写入首网的初始 EXECUTE，默认为常开 `M8000` 驱动。编辑器显式保存后如返回 `object_created_pending_registration`，在授权内正常关闭并直接核对 HCP。见[闭态用法](references/offline-editing.md#关闭工程新建-ld-子程序)和[编辑器用法](references/capabilities.md#编辑器对象创建)。

V4.12.0.3 的空白 LD 型 FB 使用 `offline-ld-fb-plan/create` 或 `object-plan --kind ld-fb` 加 `object-create`。填完整 FB 名称，默认 15 个空网络及空接口声明。用 LD 原生读取核对，新对象的登记以关闭后直接 HCP 为准。[闭态 LD FB 用法](references/offline-editing.md#关闭工程新建-ld-型-fb)

LD FB 接口用 `declarations-read` 查看。添加 BOOL 或 INT、修改已有注释和受支持的标量初值可用闭态变量操作，或用 `editor-variables` 修改已打开工程中的 LD FB 声明表。编辑器使用本次的项目登记基线和原生摘要，显式 `--save` 后再核对原生文件。[接口用法](references/offline-editing.md#ld-型-fb-接口声明)

V4.12.0.3 的 LiteST FC 可用 `offline-fc-plan/create` 或 `object-plan --kind litest-fc` 加 `object-create`。传完整名称，可选 UTF-8 初始正文。用具名 `IN`、`OUT` 声明定义接口，在 LiteST 中用 `:=` 连接输入、`=>` 连接输出。正常关闭后确认新对象登记，再重开编译。[FC 创建与调用](references/offline-editing.md#关闭工程新建-litest-fc)

## 关闭工程创建结构体

V4.12.0.3 使用 `offline-stru-plan` 和 `offline-stru-create` 新建结构体。成员按 JSON 列表顺序写入，命名成员类型须已登记。需要空结构时传 `[]`，后续先新增成员，再建立变量引用。见[离线创建用法](references/offline-editing.md#关闭工程新建结构体)。

V4.12.0.3 的命名全局变量表使用 `offline-gvt-plan/create` 或 `object-plan --kind gvt` 加 `object-create`。先创建并确认空表登记，再向准确的表追加变量。编辑器回执若显示待关闭确认登记，正常关闭后直接核对 HCP。[新建命名全局变量表](references/data-editing.md#新建命名全局变量表)

工程关闭后，可用 `offline-copy-plan/apply` 把已登记的子程序、FB、ST 型 FC 或结构体复制为新名称。预检核对新登记和已有引用，应用回执列出实际落盘及备份。[同工程复制对象](references/capabilities.md#同工程复制对象)

整理普通子程序可用 `offline-program-plan/apply`，或用 `editor-program-plan/apply` 操作打开的 AutoShop。预检核对旧名、新名、直接调用候选和 EXECUTE 子登记。编辑器应用显式保存，在授权内关闭后用 `editor-program-verify` 核对持久登记。支持普通 LiteST 改名及普通 LiteST／LD 删除。[工程对象改名和删除](references/capabilities.md#工程对象改名和删除)

工程树分组用 `program-folder-read/plan/apply`。`--category program|fb|fc` 选择程序块、FB 或 FC 分类。可创建嵌套目录、移动对象、重命名或移动整组，以及删除空目录。编辑器使用项目登记基线和 `editor-program-folder-apply/verify`，在授权内正常关闭后验证保存结果。[程序树分组](references/capabilities.md#程序树分组)


## 修改打开的正文草稿

已经打开目标标签时，先用 `editor-read --draft` 捕获准确草稿。`editor-find` 可按字面文字定位、筛选及生成所选命中的范围补丁。用 `editor-patch` 按唯一旧片段或原草稿的精确行列范围预检及修改。核对缓冲回执后，用新快照调用 `editor-save` 显式保存。[草稿补丁用法](references/source-editing.md#局部草稿补丁)

多个已打开正文需要同一字面替换时，可用 `editor-replace-plan/apply` 为各对象选择具体命中，也可限定代码、注释或字符串区域。先预检并核对差异，再写入缓冲。中途从同一个 `run.json` 续作，确认后使用指定清单显式保存。[跨对象替换用法](references/source-editing.md#跨对象查找和替换)

只撤回一次未保存补丁时，使用该次成功回执的 `backup` 和 `undo_sha256` 调用 `editor-patch-undo`。撤回前核对当前缓冲仍与补丁结果一致。[撤回用法](references/source-editing.md#撤回一次未保存补丁)

批量注释或取消注释可用 `schema: 3` 的原正文范围清单，也可先捕获当前正文选区，再用 `editor-comment`。核对预检列出的实际行范围和变化行后再应用。[注释用法](references/source-editing.md#批量注释与取消注释)

已知程序及位置时，用 `editor-goto --line` 定位 ST 正文，用 `editor-goto --network` 定位已保存的 LD 网络，用 `editor-goto --declaration` 选中精确声明名。用法见[正文定位](references/source-editing.md#定位正文)、[网络定位](references/ladder-reading.md#定位已保存的网络)和[声明定位](references/declaration-editing.md#定位已有声明)。

只知道符号时，在干净的已打开工程用 `editor-goto --symbol`。默认找定义，也可查引用或调用点。先用 `--list-matches` 查看歧义或词法候选，再用同一基线和筛选条件指定 `--match`。[符号定位](references/declaration-editing.md#按符号定位)

用 `code-query --relation accesses` 查看已保存变量的读取、写入和未判定位置。`reads` 和 `writes` 可分别筛选，也适用于 `editor-goto --symbol`。[读写位置](references/declaration-editing.md#查变量的读取和写入位置)

需要往返时，为符号跳转加 `--remember-origin`，或先运行 `editor-position-capture`。用位置文件、返回的摘要和同一会话的登记凭据运行 `editor-position-return`。[返回原位置](references/source-editing.md#返回原编辑器位置)

有多个草稿时，用 `editor-save-plan` 列明要保存的已打开标签，再用 `editor-save-apply` 和计划摘要逐项保存。支持已观察布局的正文和声明、GVT、结构表、FBI，以及梯形图标题、触点类型和设备操作数。清单外可完整读取的草稿保留。[按清单保存](references/source-editing.md#按清单保存正文草稿)

清单保存中断后，保留当前会话和最新 `run.json`，用原计划执行 `editor-save-resume`。它重核先前派发，只为未派发且仍匹配计划的草稿发出新保存。[中断续作](references/source-editing.md#继续中断的清单保存)

## 发起全部编译

需要编译时，在已打开且状态干净的 AutoShop V4.12.0.3 会话中用 `compile-run`。核对本次工程登记、PID 和源码基线。已识别的编译面板可返回完成时间和错误总数。变量地址分配提前停止时，回执返回失败阶段和错误数。已识别的 GVT 缺失类型错误可通过声明名定位。快速编译的派发和完成同秒时，需由稳定面板及同秒更新的编译产物共同确认。其他布局以原生诊断及截图为准。[编译用法和跳转](references/capabilities.md#全部编译与诊断取证)

Easy522 编译回写分配字段时，查看 `verified_gvt_allocation_changes`、`verified_fbi_allocation_changes` 和 `source_file_deltas`。GVT 中符合已识别布局的标量、数组或结构体在保持区与非保持区之间重新分配时，逐条记录 `retention_area_reallocation: true`。MAIN、普通 LD 和 LD 型 FB 的已验证连接编号变化，以及独立 LD 活动行缓存重建，记录在 `verified_ladder_order_changes`。编译变量标识记录在 `verified_registered_compile_metadata`。这些都要求本次编译证据和工程复核通过。

正文清单保存完成后，可在同一干净会话内凭原批准计划和成功回执执行编译。保留原闭态登记基线及保存备份。[保存回执接续编译](references/capabilities.md#从正文保存回执继续编译)

使用 `diagnostic_source_locations` 中已核对的正文行或 LD 网络执行 `editor-goto`。原生诊断的 `generated_line_raw` 属于编译输入坐标。 [从编译回执定位](references/capabilities.md#从编译回执定位)

## 添加厂商结构输入

V4.12.0.3 的 LiteST FB 已验 `Axis : _sMCAXIS_INFO`。打开工程时使用 `editor-variables --system-definitions-dir`，由真实选择器生成默认值。关闭工程时使用 `offline-export --system-definitions-dir`，在操作中显式引用同一工程已登记的默认输入样本。两种方式均传 `initial_value:null`，先预检并在保存后核对原生数据。见[编辑器用法](references/data-editing.md#litest-fb-的厂商结构输入)和[离线用法](references/offline-editing.md#litest-fb-的厂商结构输入)。

## 编辑 FB 或 FC 声明

V4.12.0.3 可用 `editor-variables` 新增 FB／FC 标量并修改已有字段，先预检，再显式保存。FC 声明区仅显示表头时可自动展开。适用字段、原生回执及用法见[声明新增和字段修改](references/data-editing.md#新版-fbfc-标量声明和已有字段)。

V4.12.0.3 可在已打开工程中先用 `declarations-read` 取得记录摘要，再通过 `editor-declarations-delete --dry-run` 预检。应用用 `--experimental`，显式保存再加 `--save`。回执区分缓冲、保存及回读。LiteST FB 与 6.2 LD FB 都使用 `--kind fb`，LD FB 保存后另核对原生梯形图。AutoShop 保存 GVT 产生的同名 CSV 另有备份及回执。[声明删除](references/declaration-editing.md)

## s34 关闭工程创建 LiteST FB 和结构变量

`offline-fb-plan` 预检空白或单行注释 LiteST FB，`offline-fb-create` 用计划摘要和唯一备份写入原生 FB、树目录与 HCP。先保存并关闭整个工程。V4.12.0.3 已观察的空 FB 根可创建首个 LiteST FB。含数组成员的已登记结构可通过 `offline-*` 新增 GVT 普通根，传 `initial_value:null`，地址由 AutoShop 分配。命令、适用布局及失败回执见[离线编辑](references/offline-editing.md)。

V4.12.0.3 Easy522 的空 GVT 可用文件或编辑器新增首个已登记结构变量。编辑器预检返回 `pending_first_default_row` 时，显式应用后才核对实际类型选择器。[空 GVT 结构首项](references/data-editing.md#空-gvt-新增首个结构变量)

用[梯形图只读](references/ladder-reading.md)的 `--section calls` 查看子程序调用和上游接线。V4.12.0.3 的 `append_call` 可在合格的 `MAIN.LD` 末尾追加单常开触点驱动的无参调用，目标为已登记的普通 LD 或 LiteST 子程序。适用于关闭工程的文件模式和干净活动 MAIN 标签的编辑器模式。[调用写入](references/ladder-writing.md#mainld-末尾追加子程序调用)

`insert_call` 在 `MAIN.LD` 已有空网接入相同的无参调用。按原始网号定位，保留原标题和后续执行顺序。[空网调用用法](references/ladder-writing.md#在-mainld-已有空网接入子程序调用)

`set_call_target` 按网号、图元 ID 和原子程序名替换已有无参 CALL 的目标，保留条件和接线。目标可为准确登记的普通 LD 或 LiteST；编辑器通过 AutoShop 的子程序选择器操作。[更换调用目标](references/ladder-writing.md#更换-mainld-已有无参-call-的目标)

独立 LD 6.2 的 `set_contact` 支持文件直改和干净活动标签中的编辑器操作。先读取原始网号、图元 ID、操作数和触点类型。同网同名时用下游 CALL 核对支路。V4.12.0.3 的 `replace_embedded_st` 支持普通 LD 和梯形图 FB 两种模式，按网号、图元 ID、引用和旧正文摘要核对。多个 EXECUTE 时，编辑器可按网络定位首执行行第 2 列的目标块，再单独验证缓冲和显式保存。[梯形图写入](references/ladder-writing.md)

已有活动 LD 草稿可用 `ladder-editor-diff` 检查与磁盘的网络、图元和接线差异。用同一次工程会话的闭态登记基线，回执标记草稿状态并给出两侧摘要。[梯形图草稿对照](references/ladder-reading.md#对照编辑器草稿和磁盘)

`set_operand` 可按网号、图元 ID、图元类型及原操作数，原位换普通触点或线圈的操作数。V4.12.0.3 的独立 LD 和 LD FB 均可用文件与编辑器两模式。`set_contact` 同样可切换 LD FB 的普通触点。[操作数用法](references/ladder-writing.md#原位改普通触点或线圈操作数)

V4.12.0.3 的 6.2 MAIN、普通 LD 子程序和 LD FB 可用 `insert_coil_rung` 在已有空网接普通线圈。用 `contact` 接单常开触点，`contacts` 串联最多三只常开或常闭触点，`parallel_contacts` 将上、下两只触点并联。支持闭态文件写入和已打开标签的缓冲与显式保存。[串联用法](references/ladder-writing.md#在空网串联常开和常闭触点) · [并联用法](references/ladder-writing.md#在空网并联两只触点)

空网添加置位或复位线圈时，用 `insert_coil_rung` 的 `coil_type:"set"` 或 `"reset"`。已有 SET／RST 用 `set_operand` 的 `kind:"set_coil"` 或 `"reset_coil"` 按原操作数原位修改。[SET 与 RST 用法](references/ladder-writing.md#置位和复位线圈)

上升沿 `rising_edge` 和下降沿 `falling_edge` 可放入空网的 `contacts` 串联或 `parallel_contacts` 并联。已有边沿触点可用 `set_contact` 切换类型，或用 `set_operand` 保留类型换操作数。[边沿触点用法](references/ladder-writing.md#上升沿和下降沿触点)

V4.12.0.3 的普通 LD 和梯形图 FB 已有空网可用 `insert_execute` 插入常开触点和 LiteST 执行块。闭态应用和配对恢复核对原生图与 HCP。编辑器用 `--save` 显式保存正文及工程登记，在授权内正常关闭后用 `ladder-network-execute-confirm` 核对配对。[插入及恢复用法](references/ladder-writing.md#在空网插入-execute)

恢复独立 MAIN 或普通 LD 子程序时，按[关闭工程恢复独立 LD](references/ladder-writing.md#关闭工程恢复独立-ld)预检原备份并保护当前文件。

用 `gvt-retention-read` 按精确变量名读取 GVT 掉电保持。关闭工程后沿 offline 流程修改已观察的保持标志。[变量和表](references/data-editing.md#已有全局变量的掉电保持)

在 AutoShop V4.12.0.3 Easy522 工程，用 `gvt-device-plan/apply/read` 绑定、换址、解除和回读扁平 `INT` 结构根。占用范围按登记的实际成员数展开，已验 8 字和 12 字。编辑器应用显式传 `--save`。预检检查重叠和掉电保持区，确需接受保持属性变化时在对应请求中使用 `allow_retention_change:true`。[结构体根绑定与 ST 迁移](references/data-editing.md#已有结构体根绑定-d-区)

同一命令也支持 Easy522 的 `INT`、`DINT`、`REAL` 标量及一维数组绑定 D 区，`BOOL` 标量及一维数组绑定 M 区。两区各自核算占用及与已识别 Modbus 行的共享范围。[标量和数组绑定](references/data-editing.md#已有标量和一维数组绑定-d-或-m-区)

已有 GVT 变量可用 `set name` 原位改名，覆盖已验的标量、BOOL 一维数组、D 区绑定的扁平 INT 结构根及含 INT 数组成员的未绑定结构根。闭态使用 `offline-*`，可同批更新已登记正文与已有默认监视组。编辑器使用 `table-editor-edit` 和闭态登记基线，显式 `--save` 并核对分配地址。另核对 ST、LD、Modbus 等引用。[全局变量原位改名](references/data-editing.md#已有-gvt-全局变量原位改名)

活动 GVT、结构体成员表、FB／FC 声明或全局 FBI 有未保存更改时，用 `table-editor-diff` 对照两次稳定读回的草稿和保存的原生声明，检查字段、增删行、顺序及未核对项。GVT 一维、二维 `INT` 数组的显式初值可按下标核对。[声明草稿对照](references/data-editing.md#对照变量表草稿和磁盘)

LiteST FB 声明原位改名用离线 `set name`，同批可提供 FB 和指定调用方正文。已识别的实例顶层初值键随计划同步。[FB 声明改名](references/offline-editing.md#原位改名-litest-fb-声明) · [AutoShop 变量命名与 Y1Cmd 示例](references/data-editing.md#autoshop-变量命名)

比较两份已保存并关闭的独立工程时，用 [project-diff](references/project-registration.md#对照两份已保存工程) 核对登记、正文、声明、LD 网络以及文件哈希。

对照同一会话的多个未保存标签时，用 [project-editor-diff](references/project-registration.md#对照同一工程的多个草稿) 核对正文、声明与受支持的 LD 图形。

Easy522 已登记、未绑定软元件的普通 GVT 标量可用 `set data_type` 原位改型。预检回显旧值、目标默认初值和待分配地址。支持文件 `offline-*` 和显式保存的 `table-editor-edit`。[GVT 标量改型](references/data-editing.md#已有-gvt-标量原位改型)

同一入口可原位调整显式字符串容量，以及普通一维和二维标量数组的元素类型及边界。预检回显数组初值的重置或裁剪，目标地址待 AutoShop 重分配。[字符串长度](references/data-editing.md#已有-gvt-字符串和一维数组长度) · [数组改型和维度调整](references/data-editing.md#已有-gvt-标量数组改型和维度调整)

V4.12.0.3 Easy522 中，已有 D 区绑定的 `INT`、`DINT`、`REAL` 标量或一维数组也可原位改型。保留 D 起址，预检显示旧范围和新范围，扩容检查独立 GVT 占用。[已绑定 D 区的数值改型](references/data-editing.md#已绑定-d-区的-gvt-数值改型)

已有 GVT 结构根可原位换用另一个已登记结构。旧成员初值重置为新结构默认。已绑定 D 区的扁平 INT 结构根改型保留起址，并预检新占用范围。[结构根改型](references/data-editing.md#已有-gvt-声明更换结构体类型) · [已绑定 D 区](references/data-editing.md#已绑定-d-区的结构体根改型)

结构体内已有成员可用 `set data_type` 原位改型，保留成员名、注释和顺序。支持常用标量和同元素的一维数组长度修改。编辑器显式保存，文件直改按关闭工程流程执行，重开编译后核对引用和地址。[成员改型](references/data-editing.md#结构体成员原位改型)

已打开 V4.12.0.3 的 GVT 时，可用 `table-editor-read` 完整读取，并通过 `table-editor-edit` 预检和显式保存已有变量的注释、受支持的标量初值及掉电保持。保持变化可使 AutoShop 清空目标的分配地址。定位、保存回执和重开回读见[全局变量表编辑器](references/data-editing.md#新版全局变量表的编辑器读取及注释)。

GVT 的 `move` 可在展开监视区移动标量，也可移动符合条件的一维 `INT` 数组根和结构体根。Easy522 的扁平 `INT` 结构根可保留 D 区绑定及其掉电保持属性，预检回显首末地址、位长和保持状态。复杂根逐项预检，通过 AutoShop 类型控件保留默认空初值。保存时对比原生记录与同名 CSV 监视块。[换序用法](references/data-editing.md#指定位置插入或移动-gvt-声明)

闭态 GVT 定点插入或换序遇到已有同名监视 CSV 时，重新导出工作区，并用 `offline-check` 的 `gvt_monitor_changes` 核对配对文件和计划哈希。正常配对的监视块随根声明保留。若已见空旧行可以按准确现名恢复，查看 `recovered_roots`。其他失配在预检停止。[闭态用法](references/offline-editing.md#gvt-指定位置插入和换序)

V4.12.0.3 的全局 FB 实例可用 `instances-editor-initial-read` 读取直接成员，再用 `instances-editor-edit --dry-run` 预检。已验 BOOL 和 INT 当前值以及显式保存。需要写入时使准确的 AutoShop 窗口处于前台，并使用原生哈希和唯一备份目录。[FB 实例初值](references/data-editing.md#新版-fb-实例成员初值)

需要核对 EtherCAT 轴反馈时，保存关闭工程后使用 `ethercat-pdo-read`。按精确轴名查询 TxPDO、生成变量和指定 LD 的内嵌 ST 用法。见[EtherCAT PDO 查询](references/capabilities.md#ethercat-pdo-查询)。

## s33历史本地修订：FBI初值分页与显式成员路径

本地修订`2026-11-02.s33 / CLI1.03`：开发CLI支持工具箱初值完整稀疏分页、显式结构／FB祖先路径展开与限定标量叶编辑；公共service35签名及包外90案例保持，物理选择为显式opt-in。请求与边界见[数据编辑](references/data-editing.md)，实际阶段范围见[验证说明](references/validation.md)。最终软件与ZIP结果以包外真实回执为准；仅本地，不安装或远端发布。

## s32历史本地修订：FC已有类别与数值标量类型

本地修订`2026-11-01.s32 / CLI1.03`。FC已有声明可明确修改`category`或`data_type`：输入记录原生类型CString须为空，类型限BOOL／INT／DINT／REAL，原类别须已识别；新类别限VAR／IN／OUT／INOUT，新类型限上述四种。正常界面独立对照仅VAR→OUT、INT→REAL，其余组合仅合成检查。

文件与编辑器两模式的保存、跨会话完整六列／正文／原生回读已完成；组合编译于`2026-11-01 21:57:37`、恢复编译于`2026-11-01 22:13:13`各显示0错误／9588行。最终67份原件、独立59份源码及192文件集合和全部SHA均精确恢复，关闭观察与严格停止分别留证。FBI嵌套路径仅布局观察，尚未实现。

完整软件测试及ZIP最终结果只由随后包外真实回执提供；本段不预填测试总数、包数量或构建结论。不安装、不远端发布。请求与限制见[数据编辑](references/data-editing.md)，阶段范围见[验证说明](references/validation.md)。

## s31历史本地修订：FC普通结构与FB结构ARRAY递归默认

拟议修订`2026-11-01.s31 / CLI1.03`。本轮限定原生验收、完整持久回读、组合／恢复0错误编译、正常关闭观察及最终原件恢复完成。最终完整软件、资源数量、manifest及ZIP结果以随后包外真实交付回执为准；本段不预填这些数值。仅本地，不安装或远端发布。

FC普通已登记命名结构声明（code64），以及FB一／二维结构ARRAY中更深code64成员默认、含ARRAY成员子结构的默认表示。FC沿独立三尾记录，所有新增明确null，无FB式初值／保持字段；FB结构ARRAY沿独立value／comment模板，code64继续处理准确已识别子定义，code128成员省略并保留原位置分隔符，不生成其内部元素默认值。普通结构的根注释模板仍独立，GVT／STRU普通根不是这种默认生成。

准确非空定义、真实选择器、全部可读定义哈希、未保存内容、唯一备份、CAS及旧记录／正文／不透明字节和完整回读保护保持。FC／GVT／STRU普通根只核准确身份，不递归证明成员业务合法性；FB只遍历实际code64默认依赖，省略的ARRAY不追业务元素图。FB递归格式以工作栈、活动类型路径及共享UTF-8预算实现；循环、错名／缺失／空定义、未知标量或注释语法拒绝。嵌套空注释关闭后不加07，标量空注释仍保留07；预算沿现有65533字节CString／容器边界，不是PLC容量规则。helper缺省及既有非递归模式、sharedflat和结构改名不扩。三维、IEC上下界、FB元素ARRAY、任意显式复杂初值、ARRAY成员内部元素默认构造、未知宿主记录、FC返回类型／FCI／FC中FB实例／通用新建FC仍另待。

FC与FB均沿既有offline及editor-variables入口，明确`initial_value:null`。例如准确登记非空结构`NodeData`可用作FC普通根，`NodeData[2]`或`NodeData[2,2]`可用作FB结构ARRAY；类型存在性、原生身份与全部依赖字节须准确冻结，不把示例当默认工程。FC没有初值／保持列；FB普通结构根注释默认与ARRAY子值默认分开。

正常FC三条VAR与FB八条ARRAY有独立完整wire／手写默认对照，正式两模式空／非空及四类别另行留证。本次组合编译FCI伴随不透明三字节变化按精确前后原像单例审查并最终恢复，未将它解释为地址或增加FCI编辑能力。辅助脚本派发前失败、严格释放HCP停止与另行独立原像审查／45秒续作保留各自证据，不反写旧阶段为通过。空表声明区折叠时公共几何保护仍停止；正常展开布局并完整重读后另阶段续作，不忽略guard或宣称Computer Use恢复。UI隐藏值、显示预览与原生默认分别保留；公共签名与权限边界保持。详见[分阶段验证](references/validation.md)。

# AutoShop Bridge

## s30历史本地候选：STRU命名成员与GVT普通结构引用（限定原生验收与恢复已完成）

拟议修订为`2026-11-01.s30 / CLI1.03`。三项限定原生验收、跨会话完整回读、恢复编译及最终恢复已完成：67份原件、独立59份源码和192文件集合／全部SHA均与本批基线一致；各本轮正常关闭45秒存活及精确进程事件分别留证。本段记录原生门禁完成时的状态：最终完整软件回归尚未开始，尚未构建本批包；资源数量、manifest及ZIP须由随后实际构建和包外最终回执确认，不以历史测试数或旧包清单代替。不安装、不远端发布，已安装／公开记录仍分开。范围与阶段见[分阶段验证](references/validation.md)。

新增范围分为三项：已有非空STRU中新增准确登记的普通命名结构成员；GVT新增含ARRAY成员结构的普通根引用；GVT新增含嵌套结构成员结构的普通根引用。STRU的两模式原生证据限已有非空结构，不提供空STRU容器构造或首成员新增资格；GVT覆盖两模式空／非空表。这里写入普通根类型记录，不展开子成员默认值，不沿业务依赖图递归证明类型或引用正确；FB中既有一层嵌套ARRAY默认构造仍是独立profile，不能混同为GVT／STRU初始化语法。

STRU新增仅有`op/name/data_type/comment`，没有`category/initial_value`、保持或地址字段；GVT结构新增必须显式`initial_value:null`，已观察保存原生初值为空。准确非空根定义、类型code/text和真实选择器核对、可读定义哈希冻结、原记录／正文／不透明字节、未保存内容、唯一备份、全工程并发CAS与完整原生／实际UI回读保护保持。GVT展开监视行与根声明分别读取；`...`预览不代替初值。工具不生成／复制地址，不添加CSV写入器，也不扩大结构改名、FC返回类型、深层默认、子ARRAY展开、三维／显式上下界或任意显式复杂初值范围。

首次组合验证真实编译有1错误：验证正文四处全局变量引用缺少`::`。原失败及其生成物缺失状态保留；限定修正正文后另一次编译在`2026-11-01 15:41:37`显示0错误、9596行。新结果不把首次失败改为通过，恢复编译另于`2026-11-01 16:28:23`显示0错误、9588行；限定原生及最终67／59／192恢复核对已完成，最终完整软件回归与ZIP仍另验。本地未安装、未远端发布；已安装／公开记录仍与本地候选分开。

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

工具是工程编辑的执行层：AI负责语法、声明、引用和业务语义，AutoShop编译检查结果。正常创建、删除、修改不要求先证明业务正确，不额外增加人工审批；身份、未保存内容、并发、格式、唯一备份及完整回读用于保证执行准确。未实现字段应如实说明并走已实现路径，不能把旧白名单当永久禁止。

s27历史本地候选为`2026-10-31.s27 / CLI1.03`，仅本地校验，不安装或远端发布；s26/s25原交付及验证记录保留，实际安装/公开仍s24。具体原生、软件验证和编译结果以包外本批最终回执为准，资源数量与完整性以实际manifest和check_bundle为准。两种模式支持BYTE与IP元素的一/二维ARRAY，在LiteST FB、FC、STRU直接成员及GVT分别沿各宿主独立profile执行；例如`BYTE[2]`、`BYTE[2,3]`、`IP[2]`、`IP[2,3]`。另支持准确登记、含BYTE/IP成员的扁平结构普通引用：FB VAR/IN/OUT/INOUT与GVT。继承s26直接标量及s25既有ARRAY范围，不重复把旧能力列为本批新实现。新ARRAY和普通结构引用均明确`initial_value:null`；STRU成员仅op/name/data_type/comment，没有category或initial_value。FC保留独立三尾字段且没有原生初值，不由此开放FC普通结构引用。FB数值ARRAY和GVT ARRAY沿已观察空原生默认，普通结构FB注释默认与GVT空原生默认分开核对；实际隐藏值、预览及原生串各自完整读取，不从位长、预览或标量IP默认值推算数组布局。含BYTE/IP标量成员的结构ARRAY默认构造、未知nested默认、三维、显式上下界、FB元素ARRAY及任意显式复杂初始化不由本批开放。保留准确类型/登记、定义哈希、未保存状态、并发、唯一备份、原记录/正文/不透明字节、完整回读和非目标保护；写出、保存、重开回读及编译分别记证。EtherNet/IP导出标签等工程配置对成员类型另有语义限制，声明格式受支持不等于所有网络对象均可编译；语义交AutoShop编译检查，不自动更改业务网络配置，也不通过猜地址、改UI映像或修改缓存绕过完整回读。源码契约1.2.0/r38、77合成案例/35公共签名在包外维护，不在portable包内；合成验证不代替原生保存、持久回读或编译验收。调用见[变量和表](references/data-editing.md)，边界见[能力表](references/capabilities.md)与[验证](references/validation.md)。

以下s26/s25及更早内容保留各自历史范围；旧限制仅由上述明确新范围细化，旧成功不追认为s27成功。

FB ARRAY注释读取显示及新增保存回读按正常IDE已观察的转义核对，原生快照保留原串；编辑器请求使用实际可见注释，不清洗或改写raw字段。此范围不推定其他宿主或未知控制字符，详见[变量和表](references/data-editing.md)。

s26历史本地修订`2026-10-31.s26 / CLI1.03`补齐BYTE/IP四宿主两模式直接新增，FB支持VAR/IN/OUT/INOUT。BYTE原生类型码8192、IP4096，IDE默认分别为`0`和`192.168.1.0`；GVT位长8/32。FB VAR/IN/OUT及GVT用明确字符串初值，FB INOUT及全部FC用JSON null；FC没有原生独立初值字段，STRU直接成员没有category/initial_value。IP沿已观察ATL文本控件写入并完整回读原文，不转换为推算地址。共享descriptor不开放BYTE/IP ARRAY或含这些成员结构的默认构造，未知复杂默认串仍准确报告未实现。具体原生、软件验证和编译结果以包外本批回执为准；本地候选不安装或更新云端，已完成s25及实际安装/公开s24保持。调用见[变量和表](references/data-editing.md)，阶段边界见[验证](references/validation.md)。源码契约r37/73案例/35签名由源码文档维护，不在portable包内。

s25历史本地修订`2026-10-31.s25 / CLI1.03`，ARRAY限定原生验收已完成；最终软件校验结果以本次包外交付回执为准，资源数量及完整性以实际manifest和check_bundle为准。实际安装/公开仍s24，本轮不安装或更新云端。沿既有offline、editor-variables与table-editor-edit使用准确`INT[3]`、`INT[3,2]`、`STRING<20>[2,3]`及已登记结构`TypeName[2]`等文本；默认初值为null，结构成员不带类别/初值。四宿主16组正常保存配对、42条新增记录已整文件exact，两模式空/非空保存及完整持久回读已有证据；限定新后台、正常界面及最终恢复分别编译0错误、关工程并通过45秒/事件审计，67原件/59源码已恢复核对。GVT原公共9项批超时与限定续作仍分开记录，历史vsflex/MFC故障不抹去，不宣称根因已修。调用及本机适用范围见[ARRAY开发调用](references/data-editing.md#array新增开发)与[分阶段证据](references/validation.md)。旧安装不能通过修改清单取得这些能力。

结构成员用 `set name` 原位改名。已打开工程可用 `table-editor-edit` 预检并显式保存。若预检列出需同步的关联初始化键，关闭工程后用 `structure-rename-plan/apply` 一并写入。另行修改业务正文引用。[结构成员改名](references/structure-renaming.md)

FBI已有实例的名称、注释和初值走[既有实例编辑](references/data-editing.md#fbi已有实例编辑)：文件模式修改完整原生字符串；编辑器初值明确指定工具箱成员路径，先读取真实成员旧值。文件模式不改引用，正常IDE改名可能自动保存引用，按结果清单核对。

s24沿既有命令新增含REAL、`STRING<20>`/`STRING<128>`成员的已登记扁平结构变量及FB VAR/IN/OUT/INOUT接口，两模式结构新增均显式`initial_value:null`；FB默认模板与GVT空原生初值分开处理，不把隐藏预览当原生串。原生成员注释中已观察的6/8分隔符及CRLF保留，未知初始化语法明确诊断，不清零或删注释绕过。直接REAL/STRING声明的s23已交付；裸STRING默认128，容量识别不证明所有容量均已实测。JSON、调用和边界见[变量和表](references/data-editing.md)。未知HCPP显式资格走[项目登记基线](references/project-registration.md)，关闭工程批量写入见[离线开发](references/offline-editing.md)。本轮实测和未实现范围分别见[验证](references/validation.md)和[能力边界](references/capabilities.md)，历史成功不替代调用者本次验收。

以随包固定版本的CLI处理用户指定的AutoShop工程。只调用工具；不要修改后台Python/C#、生成的清单或备份。Skill不增加授权，也不绕过宿主限制。

说明中的**文件直改模式（方法一，Direct File Mode）**对应程序标识`file`，直接读写磁盘原生文件；**编辑器操作模式（方法二，Editor Mode）**对应`editor`，操作AutoShop编辑器缓冲并显式保存。这里只统一说明名称，不改命令、参数、API或结果状态。

## 先取得输入并检查环境

明确工程绝对目录、目标对象/功能、验收条件、文件直改或编辑器操作模式，以及是否保存。遵守目标工程自己的规则；不默认选择最近打开的工程或自行复制客户工程。只读任务无需询问保存意图。

从**本次加载的SKILL.md绝对路径**取得其父目录作为`$skill`，不要使用当前工作目录猜测。下列变量由本次任务提供，全部使用绝对路径：

- `$skill`：本Skill安装目录。
- `$project`：目标AutoShop工程目录，和Skill安装目录无关。
- `$artifacts`：用户选定的独立输出目录，位于Skill和原生程序目录之外；每次工作目录/结果文件用新名称。

```powershell
$bridge = Join-Path $skill 'backend/autoshop_bridge_cli.py'
python -B "$skill/scripts/check_bundle.py"
python -B $bridge --version
python -B $bridge --help
python -B $bridge project-summary --project $project --limit 20
```

实际调用须核对CLI `1.03`及本次安装包manifest中的skill_revision；本页s31原生关口完成不等于已安装升级；完整包结果以实际manifest及包外回执为准。历史s28及其实际manifest仍可独立核对；完整性检查应为`bundle_verified`，软件校验结果另见本次包外交付回执。实际安装/公开s24的修订仍为`2026-10-30.s24`；只看CLI版本不能证明已更新，也不能用旧清单证明s28完整性。`bundle_invalid`时停止工程调用，按[环境和限制](references/environment.md#安装完整性失败)定位部署问题。安装目录额外的`.git`或缓存也会被拒绝，不能删除未知文件或改清单绕过。Python要求3.9+标准库；方法二还需要Windows交互桌面、Windows PowerShell/.NET和已打开的目标AutoShop工程。不要自行启动服务、构建辅助程序或修改全局环境。

## 最短可靠流程

1. 先有界工程摘要；需要定义/引用时用`code-context`，按需导出和读片段，避免把整工程或窗口整表倾倒到上下文。已保存内容优先文件读取，磁盘不包含未保存缓冲。
   梯形图程序/FB读取用[梯形图读取脚本](references/ladder-reading.md)。已知文件绝对路径可直接读，不依赖 HCP。先看摘要，再分页读取指定网络、引脚、连接和 FB 变量。已登记的梯形图 FB 可按[网络写入说明](references/ladder-writing.md)在末尾追加受支持的常开触点与 `MC_ResetFollowingError`。文件方式要求关闭整个工程，编辑器方式要求干净的活动标签和显式保存。
2. 选择模式。工程已关闭时，用 `offline-export/check/build/apply` 修改已登记的 ST、LiteST FB 或 FC，按程序需要增删正文行。新建 ST 子程序或 FC 可以直接提交 UTF-8 初始正文。具体命令及各原生布局资格见[离线开发](references/offline-editing.md)。工程打开时可通过编辑器操作，默认更新缓冲，显式 `--save` 才保存。保存或文件写入后重新读取当前基线。
3. 正文任务按[正文编辑](references/source-editing.md)导出、核对基线、制作唯一原文补丁、预检并调用既有写入器。变量/表/实例新增修改改读[变量和表](references/data-editing.md)；明确删除改读[声明删除](references/declaration-editing.md)，使用独立declarations-read/editor-declarations-delete或offline入口，不向旧清单塞入delete。删除不查引用、不级联，语义交编译，完整性保护仍保留。不要把变量声明塞进正文或编辑只读快照。
4. 逐条检查退出码及JSON状态后再继续。备份成功、当前原文/哈希和完整回读不能省。保存后重新导出用于后续修改；同一工程/会话串行执行。
5. 分别报告缓冲更新、原生保存、回读、用户编译反馈和业务行为验证。只读或本地候选任务完成后，不额外写入/保存。

离线开发先export冻结直接HCP和依赖，再check/build，使用返回的plan摘要apply；所有备份先于首写，完整回读后由用户重开并编译。不要自动关闭用户工程。HCP占用时，已有正文可沿原registration-capture及editor-read/sync的--registration-receipt路径；声明/创建等改读[独立项目登记基线](references/project-registration.md)，按已支持CLI显式绑定。两种凭据不混用、不默认信任旧HCPP，保存后旧文件基线失效，捕获命令本身不关开工程。

变量及接口评审可用 `declarations-review` 导出 CSV，填写选定行的 `proposal` 后用 `declarations-review-check` 预检并生成标准离线变更清单。详见[变量与接口评审](references/offline-editing.md#导出及评审变量与接口清单)。

常用只读调用：

```powershell
python -B $bridge code-context --project $project --symbol CalcDemo --max-items 20
python -B $bridge scan $project --output "$artifacts/scan.json"
python -B $bridge export "$project/CalcDemo.FC" --workspace "$artifacts/calc-work"
python -B $bridge source-read "$artifacts/calc-work" --start 1 --limit 20
```

以上`CalcDemo`及路径组成仅为合成示例；真实文件路径/名称从当次扫描取得，原生文件可能位于工程子目录，不能假定都直接放在工程根目录。先用limit安全读取；只有已知实际行数时才用end。`exported`只表示导出；`source_patch_ready`/`source_patched`分别是本地补丁预检/修改；`ready`/`editor_ready`是对应写入预检；`built`是候选；`replaced`是原生写入或恢复；`editor_updated_not_saved`是缓冲修改；`editor_saved`及`editor_saved_closed`是保存。编译文本`reported_pass`不是工具证实本轮编译。完整能力及验证范围见[能力边界](references/capabilities.md)。

## 必须停止的情况

- 退出非0、`blocked`、目标/PID歧义、未知格式/布局、未保存用户内容、磁盘与缓冲基线不同、备份失败、模态提示或结果不确定：停止依赖写入。先保存诊断摘要/备份路径、只读核对当前状态，再决定恢复或请求用户处理；不盲目重放写入、不保存旧窗口、不假定回滚。
- 闭态正文预检遇到未知原生行表字段时，报告对象、字段和实际布局。按[离线正文说明](references/offline-editing.md)处理各宿主的行表。AutoShop 重开保存后重新采集磁盘基线。单程序上限为 1000 行，含空行。
- 默认 `scan` 识别 LD。用独立读取入口查询图元和连线，按[梯形图写入](references/ladder-writing.md)选择已验操作。含内嵌 ST 的整图复制会被拒绝，磁盘正文及当前物化控件各有读取入口。系统变量保持只读。报告实际编译时间和证据来源。PLC 下载、启停和强制 IO 在工具范围之外。

## 结果交付

说明目标与修改/只读范围、产物和不可覆盖备份位置、实际JSON状态、完整回读与非目标检查结果；明确哪些仅离线/模拟、哪些是用户本轮编译反馈、哪些未验证。错误只给必要对象/阶段和诊断，不输出整个工程或敏感内容。

需要部署验收或重放冒烟时，再读[两项目验收](references/validation.md)；普通读取/编辑任务无需加载验收文档。试用结果保存在包外开发记录，不作为新AI的操作答案。不能把合成容器当成AutoShop已编译工程。
