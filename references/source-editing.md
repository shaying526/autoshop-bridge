# 正文、补丁、保存与恢复

已关闭工程时，使用[离线开发](offline-editing.md)写入 ST、LiteST FB 或 FC 的完整正文。可按程序逻辑增删行，并在同批提交需要的声明操作。新建子程序和 FC 可直接提交初始正文。

整理方式：AI 根据现有CLI和正文工作流程整理  
当前状态：后台1.03的真实调用；示例名称为合成，不是默认目标  
最后更新：2026-10-23

## 输入与只读基线

沿用SKILL.md中由加载位置设置的`$bridge`，以及用户给定的`$project`、`$artifacts`；用新外部目录`$work`。先从摘要/scan取得准确原生路径`$native`和程序名`$program`，不猜扩展名、根目录布局或变量数。

```powershell
python -B $bridge export $native --workspace $work
python -B $bridge source-read $work --search 'Ready' --context 2 --limit 5
```

原生ST/FB/FC是二进制容器，不是明文源码，不能直接做文本替换或在原生字节中搜索明文来判断写入成功。`export`生成manifest.json、original.native、source.st；FB/FC另有variables.json。只可编辑source.st，其他文件均只读。`source-read`返回`source_sha256`和有界`rows`，不是直接读IDE；优先limit，不将固定end设到实际总行数以外。

正文为空不等于读取失败：受支持容器可导出0字节的source.st，source-read按LF数+1返回1个空行。零字节原生文件或未识别布局仍应报错；不要要求用户先填代码来掩盖解析问题。尚未识别的空工程登记或行表布局需要真实样本，不能由合成空正文测试推定全部兼容。

方法二在写前需要真实编辑器基线：

```powershell
python -B $bridge editor-read --project $project --program $program --open --output "$artifacts/before.json"
```

核对目标、`modified=false`、快照source编码后的字节与original.native导出正文相等、native_sha256与manifest一致。不同即停止，保护未保存内容/缓存差异；不能仅凭标签无星号继续。文件读取/编辑器写入不需要先apply。

## 本地补丁

创建UTF8无BOM的patch.json：schema=1，source_sha256取本次source-read，operations是1..100项顺序替换。每项只有old/new，old必须非空且在当步唯一；添加更多真实上下文解决歧义，不只凭行号。下面Python示例读取本次工作目录的真实字节生成一个**合成例子的**补丁，输入`work`/`patch_file`由外部绝对Path提供；只适用于确实存在该原文的示例，不照抄哈希到其他工程。

```python
import hashlib, json
raw = (work / 'source.st').read_bytes()
document = dict(schema=1, source_sha256=hashlib.sha256(raw).hexdigest(),
                operations=[dict(old='// Example original', new='// Example revised')])
with patch_file.open('x', encoding='utf-8') as stream:
    json.dump(document, stream, ensure_ascii=False)
```

```powershell
python -B $bridge source-patch $work --patch-file "$artifacts/patch.json" --dry-run
python -B $bridge source-patch $work --patch-file "$artifacts/patch.json"
```

补丁dry-run状态为`source_patch_ready`，实际更新为`source_patched`；不能把所有预检状态猜成ready。补丁仅改外部source.st，并在patch_history保护原文；不写原生/IDE。可直接编辑普通源码，但仍须保留合法UTF8和换行，不改任何基线清单。最多1000行（LF数+1，含空行）。

`source-patch` 也接受下文的 `schema: 2` 精确范围请求。此时用工作区 `source.st` 的原始字节计算哈希和坐标。

## 编辑器操作模式（方法二）：保留项目打开

```powershell
python -B $bridge check $work --method editor
python -B $bridge editor-sync $work --project $project --program $program --dry-run
python -B $bridge editor-sync $work --project $project --program $program --open --experimental
python -B $bridge editor-read --project $project --program $program --output "$artifacts/after-buffer.json"
```

每条先检查退出码/JSON再继续；editor-sync的dry-run检查实际会话，不能同时`--open`，因此先editor-read --open。默认返回`editor_updated_not_saved`：备份成功、缓冲回读通过、原生未改，仍需用户自行保存或明确后续保存。若任务已要求保存，在**首次实际同步**命令上加`--save`；`--close`须同时保存，只关闭目标标签。

先改缓冲、后收到保存要求时，使用最新完整的 `editor-read` 快照。普通严格路径的调用如下。

```powershell
python -B $bridge editor-save "$artifacts/after-buffer.json"
```

工程打开并占用 HCP 时，可以使用同一进程重开前捕获的项目登记基线。在目标正文标签已经打开时，读取并核对指定草稿，再显式保存。

```powershell
python -B $bridge editor-read --project $project --program $program --pid $pidValue --draft --project-registration-baseline "$artifacts/project-registration.json" --output "$artifacts/current-draft.json"
python -B $bridge editor-save "$artifacts/current-draft.json" --project-registration-baseline "$artifacts/project-registration.json" --backup-root "$artifacts/backups"
```

核对 `modified`、`source_sha256`、`saved_source_sha256` 和 `native_sha256`。保存前核对快照、目标控件、登记、原生基线及其他标签状态。目标以外有草稿、活动单元格、模态或草稿内容变化时停止。保存后完整回读正文、限定声明和保护文件。加 `--close` 才关闭已保存的目标标签。返回 `partial` 时查阶段、备份和观察到的磁盘哈希。已保存的变动使旧登记基线失效。 [工程登记](project-registration.md)

快照必须仍匹配当前缓冲；不重跑旧editor-sync保存脏缓冲。保存后检查`editor_saved`、完整正文/变量和原生回读，再export到全新工作目录。不要复用保存前的旧manifest。FB/FC保存后行记录可能滞后，仍可读，文件直改模式修改另受严格保护。


## 局部草稿补丁

### 查找文字并生成替换计划

`editor-find` 使用 `editor-read --draft` 的快照，再核对实际打开的标签、草稿和原生哈希。查找默认区分大小写，`--ignore-case` 可忽略大小写。`--whole-word` 以 Unicode 字母、数字和下划线作为词内字符。`--region all` 查找全部文字，也是默认值。`--region code`、`--region comments`、`--region strings` 分别限于代码、注释或引号内文本，命中须完整落在选定区域内。先筛选区域，再计算命中编号和分页。每处命中返回一基起止行列，结束列为开区间。

```powershell
python -B $bridge editor-find "$stage/draft.json" --project-registration-baseline "$stage/registration.json" --search Marker --whole-word --ignore-case
python -B $bridge editor-find "$stage/draft.json" --project-registration-baseline "$stage/registration.json" --search Marker --whole-word --region code
python -B $bridge editor-find "$stage/draft.json" --project-registration-baseline "$stage/registration.json" --search Marker --whole-word --ignore-case --match 2 --match 4 --replace Tagged --patch-output "$stage/replace.json"
python -B $bridge editor-patch "$stage/draft.json" --project-registration-baseline "$stage/registration.json" --patch "$stage/replace.json" --dry-run
```

可重复传入 `--match` 选择命中编号，也可用 `--all` 明确选择全部命中。一次计划最多 100 处，任一所选编号不存在便停止。`editor-find` 只读草稿和写出补丁计划。核对预览后，用 `editor-patch --experimental --output` 写入缓冲，用 `editor-save` 显式保存。重新捕获后才能处理已变化的草稿。

### 跨对象查找和替换

将待改对象的正文标签保持打开。请求可提供与 `editor-find --region` 相同的 `region`。每个对象的命中编号从 1 开始，按筛选后的匹配顺序计算。在请求文件中为各对象填 `matches` 数组，或明确填 `all: true`。

```json
{"schema":1,"search":"Marker","replacement":"Tagged","whole_word":true,"region":"code","targets":[
  {"program":"SBR_CellDispatch","matches":[2]},
  {"program":"FB_CellCycle","all":true}
]}
```

```powershell
python -B $bridge editor-replace-plan --project $project --pid $pidValue --project-registration-baseline "$stage/registration.json" --request "$stage/replace-request.json" --output "$stage/replace-plan.json"
python -B $bridge editor-replace-apply "$stage/replace-plan.json" --expect-plan-sha256 $planHash --project-registration-baseline "$stage/registration.json" --output "$stage/replace-run" --experimental
python -B $bridge editor-replace-apply "$stage/replace-plan.json" --expect-plan-sha256 $planHash --project-registration-baseline "$stage/registration.json" --resume-run "$stage/replace-run/run.json" --expect-run-sha256 $runHash --output "$stage/replace-resume" --experimental
```

核对每个目标的 `match_count`、精确补丁和 `preview` 后再应用。应用保留唯一备份和 `run.json`，修改仅进入编辑器缓冲。若中途停止，使用回执字段 `run.sha256` 及同一个计划继续。已验证的缓冲会再次核对，只有尚未派发的目标才会再写。若已派发的当前缓冲与候选不一致，需先核对该目标现场。确认后使用 `editor-save-plan/apply` 显式保存所选对象。

在已打开的普通 LiteST 子程序、LiteST FB 或 ST 型 FC 标签中，先按上一段捕获 `current-draft.json`。用其 `source_sha256` 构造补丁请求。以下 `schema: 1` 按顺序执行，每个 `old` 必须在当时的正文中恰好出现一次。

```json
{"schema":1,"source_sha256":"<实际草稿的 source_sha256>","operations":[{"old":"// 原注释","new":"// 更新后的注释"}]}
```

旧文本出现多次或需要同时修改多个位置时，使用 `schema: 2`。每项的 `start`、`end` 都按补丁前的同一份正文定位，起点包含、终点不含。行号、列号从 1 开始，列按 Unicode 字符计数，中文字符和制表符各占一个计数位置。行末允许在末字符后一列取点。跨行的 `old` 要包含实际 LF 或 CRLF。

```json
{
  "schema": 2,
  "source_sha256": "<实际草稿的 source_sha256>",
  "operations": [
    {"start": {"line": 4, "column": 4}, "end": {"line": 4, "column": 8}, "old": "重复中文", "new": "只改第二处"},
    {"start": {"line": 3, "column": 1}, "end": {"line": 3, "column": 1}, "old": "", "new": "// 新增注释\n"}
  ]
}
```

预检要求范围内原文逐字节匹配，并拒绝交叠范围或同一开始位置的操作。零宽范围配合空 `old` 表示插入，空 `new` 表示删除原范围。回执的 `position_basis=original_source` 表明每项坐标及字节范围以原正文为基准，并附上旧、新片段摘要。

```powershell
python -B $bridge editor-patch "$artifacts/current-draft.json" --patch "$artifacts/patch.json" --project-registration-baseline "$artifacts/project-registration.json" --dry-run
python -B $bridge editor-patch "$artifacts/current-draft.json" --patch "$artifacts/patch.json" --project-registration-baseline "$artifacts/project-registration.json" --experimental --output "$artifacts/patched-draft.json" --backup-root "$artifacts/backups"
python -B $bridge editor-save "$artifacts/patched-draft.json" --project-registration-baseline "$artifacts/project-registration.json" --backup-root "$artifacts/backups"
```

先确认预检差异和前后哈希。`editor_patched_not_saved` 表示新缓冲全文及原生哈希已核对，输出快照可用于显式保存。`partial` 回执留阶段、备份及已派发信息，应按实际缓冲确认。其他标签有草稿、原生文件变化或原快照过期时重新核对工程。补丁由 Windows 适配器提交合成后的缓冲全文，当前位置及撤销历史另行处理。

### 批量注释与取消注释

`schema: 3` 可在同一原正文上提供多段互不重叠的选区。选区展开到所在整行。跨行时，终点如果在下一行第 1 列，该终点行排除。起止点相同则选中光标所在的一行。

```json
{
  "schema": 3,
  "source_sha256": "<实际草稿的 source_sha256>",
  "operations": [
    {"action": "comment", "start": {"line": 2, "column": 1}, "end": {"line": 5, "column": 1}},
    {"action": "uncomment", "start": {"line": 8, "column": 2}, "end": {"line": 10, "column": 1}}
  ]
}
```

`comment` 在现有缩进后插入一层 `// `，保留空行和换行。原行已有行注释时仍加一层，便于成对操作。`uncomment` 只移除缩进后实际行注释的首个 `//` 和紧接的一个空格。字符串中的 `//`、行尾注释和块内的 `//` 保持。如果原正文或结果的选区边界切入块注释或字符串，预检拒绝。遇到跨行块时，选择完整语法块。用前述 `editor-patch` 或 `source-patch` 预检并应用。

如果已经在 AutoShop 选好了正文，使用同一正文快照和捕获的选区收据也可生成补丁。用 `editor-position-capture` 回执的 `position_sha256` 作为 `$positionHash`。选区和快照须属于同一正文、同一标签及同一登记基线。

```powershell
python -B $bridge editor-position-capture --project $project --pid $pidValue --project-registration-baseline "$artifacts/project-registration.json" --output "$artifacts/selection.json"
python -B $bridge editor-comment "$artifacts/current-draft.json" "$artifacts/selection.json" --expect-position-sha256 $positionHash --action comment --project-registration-baseline "$artifacts/project-registration.json" --dry-run
python -B $bridge editor-comment "$artifacts/current-draft.json" "$artifacts/selection.json" --expect-position-sha256 $positionHash --action comment --project-registration-baseline "$artifacts/project-registration.json" --experimental --output "$artifacts/commented-draft.json" --backup-root "$artifacts/backups"
```

预检检查 `first_line`、`last_line` 和 `changed_lines`。成功应用后使用新草稿进行显式保存，或用原补丁回执的备份和摘要撤回。

### 撤回一次未保存补丁

保留本次 `editor-patch` 成功结果的 `backup` 和 `undo_sha256`。撤回入口使用同一工程登记凭据，核对备份中的原生文件、补丁、前后快照，以及当前已打开标签的完整正文和声明。若后续改动使当前缓冲不同，或该补丁已经保存，撤回会停止。

```powershell
python -B $bridge editor-patch-undo $patchBackup --expect-undo-sha256 $undoHash --project-registration-baseline "$artifacts/project-registration.json" --dry-run
python -B $bridge editor-patch-undo $patchBackup --expect-undo-sha256 $undoHash --project-registration-baseline "$artifacts/project-registration.json" --experimental --output "$artifacts/undone-draft.json" --backup-root "$artifacts/backups"
```

核对预检状态 `editor_patch_undo_ready` 和 `modified_after`。成功回执为 `editor_patch_undone_not_saved`。如果补丁前已有未保存草稿，完整恢复该草稿并保持未保存状态。补丁前为干净状态时，先核实恢复正文与原生一致，然后恢复编辑器保存点。撤回前的缓冲另有唯一备份，可用新快照继续操作。该命令没有原生保存步骤。

## 按清单保存正文草稿

V4.12.0.3 已实测普通 ST、LiteST FB 和 ST 型 FC 的指定标签保存。使用同一 AutoShop 进程在工程关闭时捕获的项目登记凭据。保持目标标签已打开，使用重复的 `--program` 参数列明保存顺序。预检回执列出选中目标及保留的正文草稿。

LiteST FB 和 FC 的正文与声明可以作为同一个标签保存。预检用 `source_sha256` 和 `variables_sha256` 固定两部分草稿，按已识别的原生记录核对声明新增、删除和字段改动。复核草稿内容时可用 `project-editor-diff`。不确定的类型或声明格式会在保存前返回具体问题。

`--program` 也接受已打开的 GVT 或结构定义标签的准确名称。表格目标支持已有行的注释、删除和已有行的相对顺序。新行、改名、换类型等变化请使用各自的编辑命令显式保存。要检查表格草稿的具体变化，可先用 `table-editor-diff` 对照。预检通过后，`draft_kind` 区分 GVT 和 STRU，`declarations_sha256` 绑定完整声明网格。清单外的已打开表格草稿也会参与保留检查。

全局 FB 实例表可用准确的打开标签名，例如 `--program 功能块实例`。支持已观察布局下的注释、删除和默认初值新增实例。若草稿含 FBI 初值改动，预检时对每个相关实例追加 `--fbi-initial-instance 实例名`。平面 BOOL／INT／DINT／REAL 以及已登记项目 FB 嵌套树中的同类标量叶可纳入清单。V4.12.0.3 另支持直接和嵌套 STRING 可打印文本，原生值逐字符核对，预检拒绝文本里的逗号和括号。CLI 展开可识别的嵌套 FB，核对完整工具箱成员表，回执用 `fbi_initial_sha256` 绑定成员实际值。原生初值省略的成员从登记基线内的 FB 声明核对默认值。保存后重读原生初值和完整工具箱。嵌套结构最多展开两层 FB 祖先，遇数组、自带显式复合初值的内部 FB 或未登记类型会停止预检。若要先编辑一个叶子，在 `instances-editor-edit` 中使用点路径并省略 `--save`，再运行选择保存。

对 V4.12.0.3 的 6.2 梯形图，可用准确的标签名将网络标题、现有触点类型和现有触点或线圈的操作数变更加入清单。预检需读到完整活动图并能恢复本机剪贴板。改动按网络和图元行列匹配到原生记录，使用相同操作数的其他支路由完整图校验保护。LD 型 FB 还核对原声明。SET/RST 线圈的操作数沿各自原生记录校验。普通梯形图草稿在清单外时，其完整图摘要参与保留检查。

串并联回路插入、已支持 CALL 和 FB 引脚操作、网络增删可用 `ladder-network-apply --buffer-receipt` 的整图回执。把准确标签加入 `--program`，用 `--ladder-buffer-receipt PATH SHA256` 传入回执及 `buffer_receipt_sha256`。预检重新读取完整图，对照原生候选、连接和声明。保存后核对完整归档与实际图。包含逻辑的网络删除可先在无 EXECUTE 的整图中生成缓冲回执，再按清单保存。涉及 EXECUTE 子登记的增删或移动沿用对应的配对工作流。

在普通 6.2 梯形图中通过 AutoShop 控件编辑后，也可直接用 `editor-save-plan --program`。已识别的串并联回路、CALL 和项目 FB 引脚改动、单个新网络或一段连续网络删除，可由活动图重建原生候选。计划用 `inferred_graph_sha256` 绑定候选及操作。多个候选产生不同原生文件或接线超出识别范围时，预检会停止。含 EXECUTE 的草稿继续使用对应的正文缓冲回执或登记保存流程。

EXECUTE 内嵌 LiteST 可和其他标签同批保存。先按[梯形图写入](ladder-writing.md#替换既有-execute-的内嵌-litest)生成正文缓冲回执。把对应 LD 标签列入 `--program`，同时传入 `--ladder-buffer-receipt PATH SHA256`。使用 `ladder-network-apply` 返回的缓冲回执路径和 `buffer_receipt_sha256`。预检核对当前会话、子登记、原生备份及实际正文。取得回执后保持该 LD 的图形及声明处于原状态。清单回执中 `embedded_sha256` 绑定正文，`graph_sha256` 为 `null`，完整图形、接线和非目标文件在显式保存后核对。该路径无需复制混合梯形图。

```powershell
python -B $bridge editor-save-plan --project $project --pid $pidValue --program $firstProgram --program $secondProgram --project-registration-baseline "$artifacts/project-registration.json" --output "$artifacts/save-plan.json"
python -B $bridge editor-save-apply "$artifacts/save-plan.json" --project-registration-baseline "$artifacts/project-registration.json" --expect-plan-sha256 $planDigest --output "$artifacts/save-receipt"
```

将上一步的 `plan_sha256` 用作 `$planDigest`。应用检查所选及保留的缓冲、磁盘和真实会话，先对全部待写目标创建唯一备份，再逐项显式保存和读回。若有未提交单元格、无法核对的脏图形或变量表、提示框或失效的计划，按回执处理对应阻断。

保存 GVT 时一并检查同名 CSV 的存在状态和哈希，把已有 CSV 备份到同一备份目录。`gvt_companion` 给出保存前后哈希和备份路径。AutoShop 删除声明后可能更新该 CSV，并短时保留旧行号。平面表会按两次完整读取的实际名称、字段和边界核对声明。旧表格计划缺少 CSV 基线时，重新预检。

检查新目录中的 `result.json`。退出码 0 表示清单已验证，1 表示拒绝且未派发保存，2 表示已发生至少一次保存派发且清单未全部通过。部分结果区分已保存、派发后未核对和未派发，核对实际文件及各独立备份后再安排余项。

## 继续中断的清单保存

保持原工程和标签在同一 AutoShop 会话内，使用原计划、登记凭据及最近一次 `run.json`。有结果时，从 `run.manifest` 和 `run.manifest_sha256` 取得路径和摘要。若结果文件缺失，可按保存前已生成的 `run.json` 字节计算 SHA-256。计划旁的 `.run.json` 和前一运行目录的 `resume.json` 记录运行链。

```powershell
$runFile = "$artifacts/save-receipt/run.json"
$runDigest = (Get-FileHash -LiteralPath $runFile -Algorithm SHA256).Hash.ToLowerInvariant()
python -B $bridge editor-save-resume "$artifacts/save-plan.json" --project-registration-baseline "$artifacts/project-registration.json" --expect-plan-sha256 $planDigest --run-file $runFile --expect-run-sha256 $runDigest --output "$artifacts/save-resume-receipt"
```

续作重新核对旧派发的磁盘正文或声明和干净编辑器。`recovered_saved` 表示已确认先前缺少保存回读的项目。仅未派发且未变化的已批准草稿会新建备份并保存。若其他草稿、已保存文件或会话发生变化，保留现场并查看 `phase` 和实际文件摘要。遗留锁须先由维护者核对原进程及锁状态。

如果已派发的 GVT 保存缺少成功日志，续作可核对已观察的平面表格单行或多行删除。它逐项核对完整监视块、其他 CSV 字节、原生保留行和干净网格。多行证据写入 `gvt_companion.deleted_monitor_names`。监视块缺失、归属不明或其他字段变化时，续作会停在该项并保留备份。

## 定位正文

V4.12.0.3 支持普通 ST、LiteST FB 及 ST 型 FC。使用关闭工程时从同一 AutoShop 进程捕获的项目登记基线，在工程重新打开后运行。目标标签已打开时可去掉 `--open`。行和列从 1 开始，列按 Unicode 码位计，可用 `--expect-source-sha256` 固定实时草稿。

```powershell
python -B $bridge editor-goto --project $project --pid $pidValue --program $program --project-registration-baseline "$artifacts/project-registration.json" --open --line 12 --column 3
```

`editor_position_verified` 表示实际光标、选区和视口已核对，当前正文及原生哈希也已复核。受支持的目标草稿保持原有内容和脏状态。若收到 `partial`，检查 `phase` 和是否已打开标签或已派发定位。

## 返回原编辑器位置

使用同一 AutoShop 进程中保持打开的原标签。用 `editor-position-capture` 读取当前位置，或在实际符号跳转时传 `--remember-origin`。捕获 LD 起点时先选中整网，确保选中网络在画布可见。

```powershell
python -B $bridge editor-position-capture --project $project --pid $pidValue --project-registration-baseline $registration --output "$artifacts/origin.json"
python -B $bridge editor-goto --project $project --pid $pidValue --project-registration-baseline $registration --symbol 'Inputs.Ready' --remember-origin "$artifacts/symbol-origin.json" --open
python -B $bridge editor-position-return "$artifacts/symbol-origin.json" --pid $pidValue --project-registration-baseline $registration --expect-position-sha256 $positionDigest
```

`$positionDigest` 取自独立捕获的 `position_sha256` 或符号跳转的 `origin.position_sha256`，使用对应位置文件。正文回执核对光标、普通选区锚点和滚动位置。LD 复核实际选中的原网络。原生文件、正文、声明或原标签身份变化时需核对回执。位置文件适用于捕获它的会话，关闭后重开的同名标签需要重新捕获。

## 文件直改模式（方法一）：关闭工程期间写原生

关闭整个工程后，从当前直接 HCP 建立离线工作区。将 UTF-8 无 BOM 的完整正文保存为 `modified.st`，将下面的请求保存为同目录的 `changes.json`。把目标名替换为 HCP 中实际登记的相对文件名。

```json
{"schema":1,"targets":[{"file":"SBR_Demo.ST","source_file":"modified.st"}]}
```

```powershell
python -B $bridge offline-export --project $project --workspace "$artifacts/file-work"
python -B $bridge offline-check --workspace "$artifacts/file-work" --changes "$artifacts/changes.json"
$plan = python -B $bridge offline-build --workspace "$artifacts/file-work" --changes "$artifacts/changes.json" | ConvertFrom-Json
python -B $bridge offline-apply --plan-file $plan.plan --expect-plan-sha256 $plan.plan_sha256 --backup-root "$artifacts/backups" --experimental
```

正文可以增删行。预检按各宿主已识别的原生布局处理行表。应用前核对计划摘要和备份，应用后重新打开工程，回读新正文并执行本轮编译。各宿主的布局和验收范围见[离线开发](offline-editing.md)。

## 恢复、编译反馈及多对象

普通源码恢复：`source-restore WORK --saved PATCH_HISTORY_DIR --expect-sha256 CURRENT_SOURCE_HASH`，状态source_restored。原生恢复：`restore BACKUP_DIR --expect-sha256 CURRENT_NATIVE_HASH`，状态replaced；从结果取得真实备份路径/当前哈希，两种恢复都保护恢复前状态，不能混用source/native哈希。原生restore不刷新IDE，也不能通用于FBI/工程登记。

用户已准备本轮编译时：

```powershell
python -B $bridge build-baseline --project $project --output "$artifacts/build-baseline.json"
# 用户执行编译并提供真实文本后，才运行下一条。
python -B $bridge build-report --project $project --baseline-file "$artifacts/build-baseline.json" --log-file "$artifacts/compiler.txt" --encoding utf-8 --output "$artifacts/build-report.json"
```

`reported_pass/fail`仅是文本报告；compile_freshness=unverified、autoshop_compile_verified=false，不伪造日志，不自动编译/读面板。真实编译和PLC行为仍分别验收。

多对象需要已有source/table工作目录和schema=1计划：project为绝对工程目录，steps每项包含id/workspace/kind（source或table）/method（file或editor）/after（前置id列表）。`change-check --plan-file PLAN`先预检，`change-run --plan-file PLAN --journal NEW_DIR --experimental`按依赖执行。editor组会保存；同一组只能一种模式，FB变量/实例新增不属于步骤，无整体事务或自动回滚。失败查看日志实际阶段，不重放旧计划。
