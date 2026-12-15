# 梯形图只读 / Read-only ladder inspection

整理方式：AI 根据实际读取接口与已记录验证整理  
当前状态：文件只读入口已验证 AutoShop V4.12.0.3 保存的独立 `.LD` 和 LD FB，兼容已支持的旧布局。限定网络写入见[梯形图写入](ladder-writing.md)。  
最后更新：2026-12-05

Use the two absolute script paths below, separately from the existing ST CLI.
Prefer saved file reads. Editor reads require the already-open target tab and
Windows desktop, may change focus/selection and briefly use the clipboard.
They never paste, edit logic, save, compile or communicate with a PLC.

## 范围与输入

支持已观察格式的`.LD`梯形图程序、`.FB`梯形图功能块：网络标题/顺序、触点/线圈/边沿/支路线、已观察指令、FB调用的类型/实例名/引脚实参、连接成员、FB局部变量，以及磁盘中的内嵌ST正文。不是渲染器、仿真器、LD转ST工具或完整编译器语义解析。未知元件/布局明确报错，不猜成空逻辑。

用户给出目标工程与已确认的原生文件绝对路径；从本次加载的Skill位置定位`$skill`。`$native`不能用猜测的文件名，`.FB`不等于一定是LD，先确认语言。文件单独读取不依赖HCP/HCPP；它不保证工程清单完整，也看不到未保存缓冲。

```powershell
$ldfile = Join-Path $skill 'backend/tools/diagnostics/inspect_autoshop_ladder.py'
$ldeditor = Join-Path $skill 'backend/tools/diagnostics/inspect_autoshop_ladder_editor.py'
python -B $ldfile --help
python -B $ldeditor --help
```

不修改随包程序或manifest。不导入未随包提供的梯形图writer、排序、生命周期或编译调度模块。既有ST写入能力仍在原CLI中，本页的“只读”限定新增梯形图入口，并不声称整个Skill禁止写入。

## 对照编辑器草稿和磁盘

V4.12.0.3 的 `ladder-editor-diff` 对照活动 MAIN、普通 LD 或 LD 型 FB 标签和它的已保存 6.2 原生文件。使用同一个进程在关闭工程时捕获的登记基线。目标标签可有一份梯形图草稿。活动单元格、其他未保存对象、外部文件变化和不明确的窗口身份会停止读取。

```powershell
python -B $bridge ladder-editor-diff --project "$hcp" --program MAIN --pid $pidValue --registration-baseline "$registration"
python -B $bridge ladder-editor-diff --project "$hcp" --program MAIN --pid $pidValue --registration-baseline "$registration" --offset 0 --limit 50 --output "$artifacts/ladder-draft-diff.json"
```

`native_sha256` 和 `buffer_graph_sha256` 标识两侧快照。差异逐项返回网络标题和位置、图元数据及连接分区，比较连接时按成员和端点核对。网络按当前序号及行列呈现，插网或删网可让后续条目的位置也出现差异。`change_count` 是差异条数，`--offset`、`--limit` 仅分页终端结果，`--output` 写完整报告。

回执的 `dirty` 来自活动标签状态。普通 LD 比较双方可读取的图元和接线，观察可能改变选区并使用已验证的剪贴板恢复流程。FB 声明草稿需另核。保存继续使用相应编辑器回执和显式保存命令。

含内嵌 ST 的梯形图返回 `coverage=partial`。命令直接读取已经展开的文本控件，无需剪贴板、导航或保存。回执区分磁盘 EXECUTE 数量和实时控件数量。先按完整正文及重复次数比较，两侧各剩一个唯一项时给出 `embedded_source_candidate`，附磁盘网号、引用和候选正文差异。重复正文或未展开的控件保持未配对。候选的网号和引用来自磁盘记录，实时控件与网号的绑定仍待核对。整图、未展开正文和接线继续列为未覆盖。同一工程的多标签报告也返回这一信息。

## 文件读取（方法一，优先）

独立 `.LD` 和 LD FB 文件读取识别 V4.12.0.3 已观察的 6.2 归档尾部，仍须完整通过图元、引脚和连接记录校验。`native_sha256` 覆盖全部原生文件字节。LD FB 的外层零尾单独检查。

下面假定`$native`已是实际扫描得到的`.LD`或LD型`.FB`绝对路径：

```powershell
python -B $ldfile $native --section summary --limit 20
python -B $ldfile $native --section network --network 1 --offset 0 --limit 20
python -B $ldfile $native --section calls --limit 20
python -B $ldfile $native --section project-calls --limit 20
```

`calls` 列出已识别的无参数 `CALL`、网络编号、原生行列和通向左母线的上游图元与连接 ID。串并联关系以这些连接记录为准。新版独立 6.2 文件中已观察的带端口 `MUL` 记录也会验证操作数与端口；未知尾字段报偏移、Kind 和实际值。

`project-calls` 列出已识别的项目 FB 调用。每条返回类型、实例名、有序引脚、网络编号、上游图元及连接。V4.12.0.3 独立 LD 已验证六列八行的两入三出 LD 型 FB 调用，以及五列四行的一入一出、五列六行的两入一出 LiteST FB 调用。Easy522 的 LD FB 也已验证内部一入一出 LiteST FB 调用，宿主局部声明可从同一原生文件读取。

读取FB局部变量：

```powershell
python -B $ldfile $native --section variables --limit 20
```

`variables`仅对LD型FB有效；普通`.LD`结果的`variable_count=null`表示该容器没有提供变量表，不能解释为0项。普通程序的全局表仍走既有table接口。

`summary.items`列网络标题和记录数，`summary.network_marker_count`是实际文件标题记录数，包含空网络，不能只看界面最后一个编号。`network`返回分页图元及相关连接，FB调用在`block`中给出`name`、`instance_name`、有序`pins`（`name/actual/direction_code/descriptor_raw`）；方向0/1/2为已观察输入/输出/INOUT。`embedded_st.source`是该记录的已保存ST正文。

`next_offset`为下一页起点，null表示本列表结束；不要每次把全文件重新倾倒到上下文。连接可能引用本页以外的图元，必须取齐对应图元才分析支路。原始ID、mapping、调用尾字段和其他unknown按原值返回，不按数字推测执行语义。网络排序会改变执行顺序；本版不提供排序。

成功为退出0，`status=ladder_fb_inspected_experimental`或`ladder_program_inspected_experimental`，`read_only=true`，`logic_semantics_verified=false`。非0时查看stderr的`status/error`，不得改格式标记或跳过未知字段。输出仅stdout，无需AutoShop运行，不修改原生文件或生成缓存（保留`-B`）。

## 编辑器读取（方法二，可选）

需要本机Windows、AutoShop V4.11.0.5、正确工程及目标LD标签已打开。`$project`为绝对工程目录，`$program`为准确对象名，`$pid`来自当前会话身份；不默认选择另一个进程。此独立入口不能自动打开缺失标签，`--activate`只切换已打开标签。只读复制可以读取普通未保存图，但不保存它；不要把窗口结果称为磁盘结果。

先核窗口，不使用剪贴板：

```powershell
python -B $ldeditor --project $project --program $program --pid $pid --activate --section window
```

对**没有内嵌ST**的普通图，整图读取后分页查看网络：

```powershell
python -B $ldeditor --project $project --program $program --pid $pid --section diagram --limit 20
python -B $ldeditor --project $project --program $program --pid $pid --section diagram --network 1 --limit 20
```

`diagram`选择整图并复制，但不会粘贴或更改逻辑。默认只允许安全备份/恢复的空或文本剪贴板；未知OLE/图像在复制前停止，不能擅自清空。用户保留内容并明确同意临时覆盖后才可加`--scratch-clipboard`，此时不恢复原内容；安装Skill不是许可。`--preserve-supported-clipboard`是已观察文本/HTML/Chromium HGLOBAL白名单的显式恢复选项，不保证任意富文本安全，两选项不能同用。

结果为`status=ladder_editor_records_read_experimental`，`source=live_windows_clipboard`，`source_disk_read=false`，`complete_logic_read=false`。按`next_offset`取齐图元与连接，整图选择过程不证明所有版本/布局的完整逻辑覆盖；运行时连接ID可能重分配，不能仅按ID数值比较两模式。

读取变量表或**当前已经物化的**内嵌ST控件，不做整图复制：

```powershell
python -B $ldeditor --project $project --program $program --pid $pid --section variables --limit 20
python -B $ldeditor --project $project --program $program --pid $pid --section embedded-sources --limit 20
```

内嵌ST整图复制曾导致AutoShop异常，当前禁止重放；磁盘完整结构和内嵌ST优先用方法一读取。`embedded-sources`没有物化控件时返回0，只是当前可见/物化数量，不代表文件没有ST。它不将控件强绑定网络，也不提供完整实时混合图；不要以磁盘正文代替未读取到的窗口正文。

注意：编辑器`variables`是整表读取，现有实现不按`--limit`截断变量表；不要把该参数当作整表访问提速或内存保护。图元、网络及物化ST列表按各自分页语义返回。

如需落地完整编辑器JSON，可给复制命令显式`--output $newOutputDirectory`。必须是全新绝对目录，位于Skill安装目录及目标工程之外；生成`editor.json`，不输出剪贴板分配区剩余容量。变量与内嵌正文读取不接受该选项。退出非0、模态、身份歧义、剪贴板恢复失败或未知布局时，保留错误，先核对现状，不盲目重复。

## 定位已保存的网络

在 V4.12.0.3 同进程重开已捕获项目登记基线的工程后，可用主 CLI 按磁盘网络序号定位干净的独立 LD 或 LD FB。提供精确已登记程序名，网络从 1 开始。要保留画布证据时，用 `--output` 指定工程外的新 PNG。

```powershell
python -B $bridge editor-goto --project $project --pid $pidValue --program $program --project-registration-baseline "$artifacts/project-registration.json" --open --network 2 --output "$artifacts/network-2.png"
```

选区及图形视口会随操作移动。仅在画布中读到实际选中网络且原生哈希一致时返回 `editor_position_verified`。未确认的画布布局返回 `partial`，可用已记录的 PNG 核对。该入口没有写图、保存、编译或剪贴板操作。

## 验证与限制

既有真实证据：Windows10 / AutoShop V4.11.0.5 / Python3.9.1；普通LD程序、33变量的LD型FB、边沿/SET/RST探针及磁盘内嵌中文/空ST记录已与界面核对。读取不等于执行语义/编译/设备行为已验收。旧版Skill s5没有这些读取资源；s6本轮打包、重定位、真实只读复测状态见随包[验收说明](validation.md)，不据历史能力冒充新电脑验收。

完整实时含 ST 整图、未知元件布局、排序、自动打开缺失 LD 标签、自动编译和 PLC 操作在本入口范围之外。默认 `scan` 和公共 service 返回 LD 识别结果，网络详情用本页独立脚本读取。
