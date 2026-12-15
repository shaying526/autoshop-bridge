# 明确删除已有声明

使用本包 CLI 1.03 的 `editor-declarations-delete` 和本次读取的哈希。删除使用独立清单。

AutoShop V4.12.0.3 已验 LiteST FB 与 ST 型 FC 的预检、删行、显式保存及重开。如果 FC 只显示表头，Bridge 会展开已识别的声明区。FB 保存从嵌入归档 6.1 转为 6.2 时，回执返回 `fb_archive_62_normalized`。正文和幸存声明仍逐字节核对。V4.11.0.5 的既有表格删除入口保持可用。

删除不检查引用、调用或类型使用者，不自动级联修改正文或其他定义；模型/用户安排引用处理，AutoShop编译检查语义。目标身份、格式边界、旧记录/文件哈希、外部修改、唯一备份及完整回读仍必须通过。编辑成功不等于编译通过。


V4.12.0.3 已验 FB／FC 空表新增一条声明后，保存、重开、删至空表并再次重开。新版 GVT 已验非空结果的删除及持久读回。GVT 对应的同名 CSV 由 AutoShop 保存时更新，Bridge 在写前保护已有文件，返回 `gvt_companion` 的路径、备份和前后哈希。V4.12.0.3 已验将单项 GVT 删为空表，显式保存、重开原生回读及编译通过。

## 定位已有声明

在已打开的 V4.12.0.3 工程中，用 `editor-goto --declaration` 选中 LiteST FB、ST 型 FC、结构体、GVT 或 FBI 的已有声明名。用准确的树标题或登记相对文件名，声明名称区分大小写。登记基线须来自同一 AutoShop 进程关闭该工程时的直接 HCP。可从 `declarations-read` 取得准确名称和原生哈希。

```powershell
python -B $bridge editor-goto --project $project --pid $pidValue --program "Parameters.gvt" --project-registration-baseline "$artifacts/registration.json" --open --declaration "Setpoint" --expect-native-sha256 $nativeHash
```

`--open` 允许在已打开的工程中打开目标标签。成功回执包含 `position_kind=declaration`、`declaration_ordinal`（一基声明序号）、`selection_verified` 及内容保护结果。AutoShop 会切换标签、滚动或展开 FC 声明区。该操作只选中名称单元格，无需保存。它要求实际声明名称及顺序与磁盘相符，表格须处于干净状态。

大型 GVT 定位按页读出全部物理全名称，核对声明顺序及展开成员，再定位确切名称单元格并回读。回执中的 `physical_row` 是包含展开成员的界面行，`declaration_ordinal` 是原生声明序号。大型表格需等待选中前后的两次完整分页。若返回 `partial`，按 `phase` 确认停在名称回读、选中或最后回读。此流程只用于定位，完整字段读取继续使用 `table-editor-read`。

## 按符号定位

在干净、已打开的工程中使用同一 PID 的直接登记基线。`--symbol` 接受单一名称或 `对象.成员`。默认关系为 `definitions`。`--program` 可按确切登记对象或对应文件筛选。查询和定位均按已保存的代码及声明核对。示例中的符号和文件名须换成本次工程的实际名称。

```powershell
python -B $bridge editor-goto --project $project --pid $pidValue --project-registration-baseline $registration --symbol 'Inputs.Ready' --open
python -B $bridge editor-goto --project $project --pid $pidValue --project-registration-baseline $registration --symbol 'SBR_Inspect' --relation callers --program 'MAIN.LD' --list-matches
python -B $bridge editor-goto --project $project --pid $pidValue --project-registration-baseline $registration --symbol 'SBR_Inspect' --relation callers --program 'MAIN.LD' --match 1 --open
```

`--list-matches` 每页最多 20 项，可传 `--offset` 或使用返回的 `next_offset`。它保留原标签和位置。`--match` 使用该列表的一基 `match_ordinal`，沿用相同登记基线、关系和筛选条件。存在多个候选或只有词法依据时，CLI 返回候选并等待明确选择。无匹配、歧义或序号越界均在导航前停止。

ST 引用和调用定位到实际行列，声明定位到名称格，结构定义激活对应标签。已观察的原生 LD 支持定义首网、无参 CALL 和直接触点／线圈操作数。LD 回执验证整网选中，`selected_match.element_id` 指明所查图元。对动态、间接和复杂引脚引用，索引覆盖仍有限，回执会返回证据类型及覆盖状态。

### 查 FB 和子程序的调用点

修改接口前，在已保存工程中按 FB 类型、实例名、`宿主名.实例名`、FC 名称或无参 CALL 的子程序名查询。结果合并 LiteST、已识别 LD 与 LD FB 的原生调用，以及这些图中 EXECUTE 的内嵌 LiteST。可用 `--limit` 和 `next_offset` 分页。

```powershell
python -B $bridge code-query --project $project --symbol 'FB_DeviceCycle' --relation callers --include-ladder-calls
python -B $bridge code-query --project $project --symbol 'MAIN.fbDeviceCycle' --relation callers --include-ladder-calls
```

LD 项目 FB 调用返回网络号、图元 ID、原生哈希、类型、实例、匹配依据及各引脚的名称、方向和实际操作数。空实参保留为空字符串。方向码 `0` 为输入、`1` 为输出、`2` 为输入输出。无参 CALL 返回所在网络和目标。结合 `instances` 或 `type-users` 查询声明，并可把已核准的 LD 引脚改接交给 [对应的写入入口](ladder-writing.md#原位改项目-fb-引脚)。

LiteST 中可解析的调用返回 `named_arguments`。每项列出参数名、一基行列、绑定符 `:=` 或 `=>` 与 `actual.text`，超长实参标为 `actual.truncated`。EXECUTE 命中还返回父文件的原生哈希、`embedded_reference`、`embedded_source_sha256`、网络号和图元 ID；行列相对于该块正文。已识别的 LD FB 本地声明优先于全局实例，同一个块可同时查到独立内外层调用。

`ladder_files_scanned` 和 `ladder_files_skipped` 报告这次专门扫描的覆盖；`unsupported_program_objects` 仍反映通用索引。结果基于已保存的文件，保持 `coverage=partial`。位置参数、未识别的图、间接引用和编译器解析结果仍需核对。省略选项时沿用原调用查询。

### 查变量的读取和写入位置

使用 `code-query` 查询已保存的工程。`accesses` 返回所有候选，包括 `unresolved`。`reads` 和 `writes` 分别筛出可判定的读取和写入，已识别的 `read_write` 同时进入两者。`access_counts` 给出筛选和分页前的各类计数，`ladder_files_scanned` 列出成功解析的 LD 文件。每条结果提供 `access_evidence`，供调用者核对判定依据。

```powershell
python -B $bridge code-query --project $project --symbol 'Inputs.Ready' --relation accesses
python -B $bridge editor-goto --project $project --pid $pidValue --project-registration-baseline $registration --symbol 'Inputs.Ready' --relation writes --list-matches
python -B $bridge editor-goto --project $project --pid $pidValue --project-registration-baseline $registration --symbol 'Inputs.Ready' --relation writes --match 1 --open
```

ST 识别显式赋值、值表达式、数组下标、`=>` 输出目标，以及有唯一项目接口依据的具名 `IN`／`INOUT`。注释、字符串和形参标签不作为变量引用。LD 按已解析的触点、普通／SET／RST 线圈和块引脚方向判定。在梯形图中跳转到整网，回执另带图元 ID。有内嵌 ST 的记录还返回正文行列与正文哈希，编辑器跳到所在网络。

返回的 `coverage` 为 `partial`。未知调用方向、间接写入、运行时别名和未解析的格式仍需核对。磁盘查询基于已保存文件，定位按当前登记基线核对实际编辑器位置。要返回起点，在跳转时加 `--remember-origin`，再用 `editor-position-return`。[返回原编辑器位置](source-editing.md#返回原编辑器位置)

## 支持范围

| 目标 | 文件直改模式 | 编辑器操作模式 | 删除最后一项 |
| --- | --- | --- | --- |
| 已识别 ST／LiteST FB 变量 | offline 系列 | `editor-declarations-delete --kind fb`，V4.11.0.5 与 V4.12.0.3 | 支持 |
| 已识别 6.2 LD FB 声明 | offline 系列 | `editor-declarations-delete --kind fb`，V4.12.0.3 | 支持 |
| 已识别 ST FC 变量 | offline 系列的独立声明删除批次 | `editor-declarations-delete --kind fc`，V4.11.0.5 与 V4.12.0.3 | 支持 |
| 结构成员 | offline系列 | editor-declarations-delete --kind stru | V4.11.0.5菜单禁用，至少留一项 |
| GVT 声明 | offline 系列 | editor-declarations-delete --kind gvt，V4.12.0.3 和 V4.11.0.5 | V4.11.0.5 和 V4.12.0.3 已验严格空表 |
| FBI 全局实例 | offline 系列，按准确实例记录删除 | `editor-declarations-delete --kind fbi`，V4.11.0.5 与 V4.12.0.3 | 两个版本均已验已观察的完整空表格式 |

LD FB 需要同一工程的直接 HCP 或当次已验证的项目登记基线；其幸存声明和已识别的梯形图原生记录随保存后的完整回读一起核对。其他文件为 LD／FBI／SVT 时，引用覆盖不明仍可删除已识别的目标。FBI 候选只更新计数并移除完整目标记录，保留幸存记录、地址及不透明前后容器。空 FBI 首项和第二项由 `instances-editor-add` 实现。[实例操作](data-editing.md#全局fb实例)

## 取得当前基线

变量沿用SKILL.md：skill安装目录、目标工程及输出目录相互独立。以下Block及probeLocal都是合成名称，实际路径由本次扫描或用户明确提供。

```powershell
python -B $bridge declarations-read "$project/Block.FB" --output "$artifacts/declarations-before.json"
```

支持.FB/.FC/.stru/.gvt/.fbi。结果文件含status=read、read_only=true、kind、declcount、native_sha256、declarations及authorizes_write=false。每项有name、record_sha256及已取得的类别/类型/注释/初值基本定义，不带ST正文。指定output时stdout仅摘要；不指定时stdout返回完整JSON。输出文件必须全新。

制作独立changes.json（1–32项），名称必须准确，expected_record_sha256取该项本次实际record_sha256：

```json
{"schema":1,"operations":[
  {"op":"delete","name":"probeLocal","expected_record_sha256":"<本次记录哈希>"}
]}
```

示例中的哈希须替换为真实结果，不能猜测。读取不构成写入授权。当前delete不与add/set混用；需要组合时分阶段、完整回读后更新基线。

## 编辑器操作模式

目标工程必须已打开且身份/PID明确。命令可通过--open打开目标标签，不会打开或关闭整个工程。

```powershell
python -B $bridge editor-declarations-delete --project $project --object Block --kind fb --changes "$artifacts/delete.json" --expect-sha256 $nativeHash --pid $pidValue --dry-run
python -B $bridge editor-declarations-delete --project $project --object Block --kind fb --changes "$artifacts/delete.json" --expect-sha256 $nativeHash --pid $pidValue --open --save --experimental --backup-root "$artifacts/backups"
```

$nativeHash取native_sha256，$pidValue是目标本次PID。dry-run只核对已打开标签，不开标签、不删除、不保存；若尚未打开，先按授权editor-open或对应表读取命令打开。真实执行需experimental；省略save只改缓冲。命令使用已观察的正常整行删除菜单，核对全部幸存行、正文及非目标文件；保存要求完整原生匹配。LiteST FB 可接受已观察的原生归档升级或行表刷新。

### 在 LD FB 编辑器中删除声明

在关闭工程时捕获直接登记基线。用同一进程打开工程和准确的 LD FB 标签，使用 `declarations-read` 返回的原生摘要及所选声明记录摘要。以下 `$program` 是准确的 LD FB 名称。

```powershell
python -B $bridge editor-declarations-delete --kind fb --project $project --object $program --pid $pidValue --project-registration-baseline $registration --changes "$artifacts/delete.json" --expect-sha256 $nativeHash --dry-run
python -B $bridge editor-declarations-delete --kind fb --project $project --object $program --pid $pidValue --project-registration-baseline $registration --changes "$artifacts/delete.json" --expect-sha256 $nativeHash --experimental --save --backup-root $backups
```

保存后检查 `declarations_saved_verified`、数量和目标摘要。若 AutoShop 重排记录或重新编号连接，回执会给出对应的 `native_validation`。校验仍要求图元、网络、连接成员和幸存声明匹配。省略 `--save` 时回执只证明声明表缓冲，原生梯形图校验在显式保存后进行。

### 在编辑器中删除全局 FB 实例

先用 `declarations-read` 取得 FBI 文件和所选实例的摘要。使用当前打开的准确实例表标签和同一进程的闭态登记基线。`delete.json` 中每项为准确的全局实例名，FB 类型定义由工程登记保持。命令通过 AutoShop 的“删除行”操作核对剩余整表，保存后再核对原生记录和地址。

```powershell
python -B $bridge editor-declarations-delete --kind fbi --project $project --object $instanceTable --pid $pidValue --project-registration-baseline $registration --changes "$artifacts/delete.json" --expect-sha256 $nativeHash --dry-run
python -B $bridge editor-declarations-delete --kind fbi --project $project --object $instanceTable --pid $pidValue --project-registration-baseline $registration --changes "$artifacts/delete.json" --expect-sha256 $nativeHash --experimental --save --backup-root $backups
```

需要仅修改缓冲时省略 `--save`。可将该表加入 `editor-save-plan` 清单，预检后由 `editor-save-apply` 显式保存。[按清单保存](source-editing.md#按清单保存正文草稿)

V4.12.0.3 的实际保存可能将仍未分配地址且使用默认初值的保留行标记从 `0` 改为 `0x100`。直接保存使用 `native_validation=fbi_unallocated_flags_normalized` 报告这一差异。校验要求地址、其余记录字节和两个容器保持。

- declaration_delete_ready：预检通过，未执行删除。
- declarations_updated_not_saved：仅缓冲修改，requires_manual_save=true。
- declarations_saved_verified：已保存且完整回读通过；declaration_count为结果数量，sha256为保存后原生哈希，native_validation为exact或限定FB行表归一化。
- reference_check=not_performed_by_design：按设计未查引用，不是遗漏；autoshop_compile_verified=false表示未编译。

备份路径backup中有原件、操作前整表、预期结果和阶段日志。失败抛错可能已有部分缓冲修改或已经保存；日志保留stage、completed_operations、save_requested及错误。不盲目重放、不保存未知缓冲、不假定自动回滚。单次辅助超时不等于整个操作时限；没有公开进度或取消。

## 文件直改模式

先保存需要保留的修改并关闭整个工程，随后按[离线开发](offline-editing.md)export/check/build/apply/restore。关闭单个FB标签不足以重载。将操作放在目标的variable_operations中：

```json
{"schema":1,"targets":[
  {"file":"Block.FB","variable_operations":[
    {"op":"delete","name":"probeLocal","expected_record_sha256":"<本次记录哈希>"}
  ]}
]}
```

file为准确登记相对路径。FB可显式另给source_file修正文，这不是自动引用清理；FC删除不接受source_file。冻结直接HCP/全部基线，使用外部plan摘要，首写前完成全部唯一备份，写后完整回读并保护非目标文件。applied仅磁盘成功，需用户重开工程，再回读和编译。多文件无整体事务/自动回滚。

恢复文件批次优先使用其offline-restore receipt及外部摘要。单原件backup/restore也支持已识别FBI，要求原件/当前profile可解析、源目标扩展匹配、当前哈希和恢复前新备份。文件恢复同样先关闭工程，之后重开，不能在旧窗口上保存回去。

## 验证边界

后台已在Windows10 / AutoShop V4.11.0.5 / Python3.9.1独立副本验证：两模式明确删除、FB/FC/GVT/FBI严格profile删空及备份恢复；保留引用可导致预期编译错误，恢复后全部编译0错误。窗口GVT展开监视与声明缓存重叠的读取已修复并实测，不以磁盘值冒充窗口值。包本身的合成冒烟不是AutoShop验收，更不是设备运行验证；空FBI正式首项/第二项保存、重开和完整回读已验；删空保留调用时3错误，恢复71项后全部编译0错误。新机器/版本、新空白工程严格登记及未知profile另验。
