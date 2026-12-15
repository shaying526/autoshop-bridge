# 变量、结构、全局表与实例

## AutoShop 变量命名

- 汇川 H5U／Easy 编程手册 §7.3.2 说明全局变量可用字母、数字和下划线，首字符不能是数字或下划线。本机 AutoShop V4.12.0.3 中文帮助也列出中文字符，首字符可用字母或中文字符。
- 避开与软元件地址、常数、标准类型、指令、子程序或中断程序重名。关键字包括 `ARRAY`、`TRUE`、`FALSE`、`ON`、`OFF` 和 `NULL`。
- `Y1`、`Y2`、`Y3` 是输出软元件地址。三工位工程把它们用作 `FB_CncYMap` 的结构体 OUT 时曾发生编译崩溃。改为 `Y1Cmd`、`Y2Cmd`、`Y3Cmd` 并同步引用后编译通过。V4.12.0.3 Easy522 闭态声明预检，以及有直接 HCP 或已核对登记基线的 FB／FC 编辑器新增预检，可识别完整 `X`／`Y` 八进制地址及 `D0`～`D7999`。命中返回 `soft_element_name_conflict`。其他保留名按工程和编译器核对。

出处为[汇川编程手册 §7.2.1 位软元件](https://portal-file.inovance.com/owfile/ProdDoc/SC/19012249-SC/A20/19012249-SC_A20_H5U%20and%20Easy%20Series%20Programmable%20Logic%20Controller%20Programming%20Guide_EN_20260616.pdf#page=118)、[§7.2.2 字软元件](https://portal-file.inovance.com/owfile/ProdDoc/SC/19012249-SC/A20/19012249-SC_A20_H5U%20and%20Easy%20Series%20Programmable%20Logic%20Controller%20Programming%20Guide_EN_20260616.pdf#page=119)及[§7.3.2 定义变量](https://portal-file.inovance.com/owfile/ProdDoc/SC/19012249-SC/A20/19012249-SC_A20_H5U%20and%20Easy%20Series%20Programmable%20Logic%20Controller%20Programming%20Guide_EN_20260616.pdf#page=123)。对应本机帮助为「位软元件」「字软元件」「定义变量」。

## 已有 GVT 标量原位改型

AutoShop V4.12.0.3 Easy522 当前验证 `BOOL`、`INT`、`DINT`、`REAL` 之间的改型。目标须为已登记、未绑定软元件的普通标量。原位置、名称、注释和已识别的保持属性保留。改型会清空已分配地址，交由 AutoShop 编译分配，并按新类型重置初值。`BOOL` 为 `OFF`，`INT` 和 `DINT` 为 `0`，`REAL` 为 `0.000000`。

```json
{"op":"set","name":"gLimit","field":"data_type","expected":"INT","value":"REAL"}
```

文件方式在整个工程保存并关闭后，将此操作放入相应 GVT 目标的 `variable_operations`，走 `offline-export/check/build/apply`。编辑器方式使用 `table-export`，将操作放入工作区 `changes.json` 的 `operations`，用 `table-editor-edit --dry-run` 预检，再显式保存。两条路径的 `gvt_type_changes` 回显原类型、原初值和原生地址与计划字段。

```powershell
python -B $bridge table-export "$nativeGvt" --workspace "$work"
python -B $bridge table-editor-edit "$work" --project "$project" --table "变量表" --pid $pidValue --project-registration-baseline "$registration" --dry-run
python -B $bridge table-editor-edit "$work" --project "$project" --table "变量表" --pid $pidValue --project-registration-baseline "$registration" --experimental --save --backup-root "$backups"
```

需要指定新初值时，可在改型后追加 `set initial_value`。其 `expected` 填上文的新类型默认值。外部引用由调用者核对，实际使用由 AutoShop 编译检查。

## 已有 GVT 字符串和一维数组长度

使用相同的 `set data_type` 流程提交明确的旧容量和新容量。AutoShop V4.12.0.3 Easy522 支持已登记、未绑定软元件的 `STRING<n>` 及 `BOOL`、`INT`、`DINT`、`REAL` 一维数组。同一数组的元素类型保持一致，原生初值需为已识别的空默认。受影响的地址交由 AutoShop 重分配。

```json
[
  {"op":"set","name":"sLabel","field":"data_type","expected":"STRING<12>","value":"STRING<20>"},
  {"op":"set","name":"iBuffer","field":"data_type","expected":"INT[4]","value":"INT[9]"}
]
```

放入 [闭态工程变更清单](offline-editing.md#已有-gvt-声明调整长度) 或 `table-editor-edit` 的 `operations` 数组。预检的 `gvt_type_changes` 可核对两侧容量、初值和地址。字符串缩短仍保留原初值的原生字节，即使其内容超过新容量。需要缩短字符串初值时提交明确的 `set initial_value`，并核对重开、当次编译结果及使用方对容量的假设。

## 已有 GVT 标量数组改型和维度调整

用 `set data_type` 指定旧类型和新类型。例如把 `INT[4]` 改为 `REAL[4]`，或把 `INT[2,3]` 改为 `INT[2,2]`。V4.12.0.3 Easy522 支持已登记、未绑定软元件的 BOOL、INT、DINT、REAL、BYTE、IP 一维和二维数组。声明顺序、注释和保持属性保留，地址交由 AutoShop 重新分配。

更换元素类型或在一维和二维之间切换时，旧的显式成员初值清空。同一元素类型和维数下缩小边界时，保留边界内的原索引或坐标。比如 `INT[2,3]` 缩成 `INT[2,2]` 后，`[1,0]` 保留，`[0,2]` 移除。预检列出实际旧初值和裁剪结果。无法识别的显式初值布局在写前拒绝。

沿用本页的文件和编辑器流程。闭态应用按计划摘要创建唯一备份。编辑器显式保存后比对真实缓冲初值和磁盘原生记录。再重开核对声明，执行本次全部编译。

## 已有 GVT 声明更换结构体类型

对未绑定软元件的既有根行，用 `set data_type` 指定工程中已登记的两个非空结构。原位保留变量名、顺序、注释和保持属性。AutoShop 更换结构时恢复新结构的默认初值、清空旧分配地址，即使两种结构的成员和位长完全相同。预检的 `gvt_type_changes` 回显旧原生初值和改型后的空默认记录。

```json
{"op":"set","name":"gStationConfig","field":"data_type","expected":"ST_RecipeSmall","value":"ST_RecipeWide"}
```

工程关闭后走 [闭态结构改型](offline-editing.md#已有-gvt-结构体根改型)。编辑器使用本页的 `table-export` 和 `table-editor-edit --dry-run`，再显式保存并回读。验收覆盖 V4.12.0.3 Easy522 的平面 INT 结构和含一维 INT 数组成员的结构。编译后核对新分配和现有调用方的结构引用。

### 已绑定 D 区的结构体根改型

V4.12.0.3 Easy522 的已绑定 D 字区结构根可用 `set data_type`。两侧定义须准确登记、非空，支持普通嵌套结构和混合 BOOL、INT、DINT、REAL 标量及其一／二维数组。已验扁平 INT 的等宽换型、缩窄与拓宽，以及混合扁平和嵌套结构的双向更换。改型保留 D 起址和根声明属性，显式成员初值改用新结构默认值，各成员顺序以新结构定义为准。

```json
{"op":"set","name":"gStationConfig","field":"data_type","expected":"ST_PressRx12","value":"ST_PressRx8"}
```

文件方式用关闭工程的 `offline-export/check/build/apply`，编辑器用已核对登记基线和 `table-editor-edit --dry-run`，再显式保存。两种预检的 `gvt_type_changes.device_range` 包含原范围和目标范围。拓宽碰到独立 GVT 变量、字内位或跨越 D999／D1000 时停止。先提交两侧结构及其子定义的修改，再单独改绑定根。重开编译后用地址清单和 `gvt-device-read` 核对分配位宽、成员位址及原有 Modbus 引用。

## 已绑定 D 区的 GVT 数值改型

V4.12.0.3 Easy522 上，可用 `set data_type` 修改已有 `INT`、`DINT`、`REAL` 标量，或以这三类为元素的一维和二维数组。改型保留原 D 起址、名称、顺序、注释和保持属性，分配值交给编译刷新。初值沿普通改型规则处理。

```json
{"op":"set","name":"WordsD","field":"data_type","expected":"INT[4]","value":"INT[6]"}
```

工程关闭后用 [离线编辑](offline-editing.md#已有-gvt-声明调整长度) 的 `offline-export/check/build/apply`。编辑器用准确项目、已打开的表、`table-export` 和 `table-editor-edit --dry-run`，再传 `--experimental --save`。在 HCP 被占用时使用本次关闭工程捕获并核准的登记基线。`gvt_type_changes` 中的 `device_range` 返回 `first`、`before_last` 和 `after_last`，均为包含端点的 D 编号。

若扩容占用的新字与独立 GVT 声明重叠，或该范围的占用无法确认，应用前停止。新占用中的 D 字内 BOOL 也算重叠。调整后的末址须在 D7999 以内。保存重开后，界面可能已显示 D 地址预览，而磁盘仍为待分配值。核对类型和 D 起址后，执行 F7 并按编译清单核对实际位宽及落盘地址。涉及 Modbus 共享缓冲时，核对对应任务长度。[绑定结构根](#已绑定-d-区的结构体根改型)

## 已绑定 M 区的一维 BOOL 数组调整长度

V4.12.0.3 Easy522 的已有 `BOOL[n]` 根可在原 M 起址扩容或缩容。使用与上节相同的两种入口，在变更清单中指定准确旧长度和新长度。

```json
{"op":"set","name":"BitsGrow","field":"data_type","expected":"BOOL[8]","value":"BOOL[12]"}
```

`gvt_type_changes.device_range` 同时给出 `area: "M"`、首址和变更前后的包含端点的末址。保持状态和原 M 起址随声明保留，编译刷新地址及位宽。预检拒绝新占用与独立声明重叠、跨 M999／M1000 保持边界或末址超过 M7999。原生样本覆盖默认初值数组的扩容与缩容。写后重开核对类型、设备地址及 `VarNameAndAddr.csv`。

## 保留 D 或 M 起址调整二维数组尺寸

同一组文件和编辑器命令接受准确的旧维数、新维数及变量名。例如以下已有 `REAL[2,3]` 在 D730，已有 `BOOL[2,3]` 在 M1260。改完分别占 D730～D745 和 M1260～M1267。预检对比改前和改后的末址，重开 F7 分别核对 256 位及 8 位。

```json
{"schema":1,"operations":[
  {"op":"set","name":"BoundRealShape","field":"data_type","expected":"REAL[2,3]","value":"REAL[2,4]"},
  {"op":"set","name":"BoundBoolShape","field":"data_type","expected":"BOOL[2,3]","value":"BOOL[2,4]"}
]}
```

编辑器将示例写入 `table-export` 工作区的 `changes.json`。闭态时把 `operations` 内的条目放到对应 GVT 目标的 `variable_operations`。保留原地址和保持属性，实际分配由本轮编译确认。

## 新版已有结构体成员维护

V4.12.0.3 已验 `table-editor-edit` 新增 REAL 成员并修改已有成员注释。删除单项走 `editor-declarations-delete --kind stru`，按实际成员名及 `declarations-read` 返回的 `record_sha256` 建立删除清单。先捕获关闭工程的登记基线，再用同一进程打开工程和结构体标签。预检与应用使用同一基线，应用另保留唯一备份并回读全部幸存成员。

```powershell
python -B $bridge editor-declarations-delete --project $project --object $structure --kind stru --pid $pidValue --project-registration-baseline "$artifacts/registration.json" --changes "$artifacts/delete.json" --expect-sha256 $nativeHash --dry-run
python -B $bridge editor-declarations-delete --project $project --object $structure --kind stru --pid $pidValue --project-registration-baseline "$artifacts/registration.json" --changes "$artifacts/delete.json" --expect-sha256 $nativeHash --experimental --save --backup-root $backups
```

`--save` 明确请求落盘。已验删除后保留其他成员及原顺序，关闭再重开后与原生一致。成员改名支持编辑器预检，需同步关联初始化键时用闭态计划。[结构成员改名](structure-renaming.md)

### 结构体成员原位改型

按准确成员名提交 `set data_type`，保留成员名、注释和声明顺序。支持 `BOOL`、`INT`、`DINT`、`REAL` 标量之间的改型。已有一维或二维数组可在 `BOOL`、`INT`、`DINT`、`REAL`、`BYTE`、`IP` 和项目已登记结构之间更换元素类型，也可同时调整元素个数或维数。示例中的 `ST_Sample` 须为工程中已登记的结构，类型名须与原生定义精确匹配。改型后重开工程、核对 GVT 和 FB 中的引用、数组下标和外部初值，再编译核对分配地址。

更改关闭工程中的成员，用 [离线结构成员改型](offline-editing.md#已有结构体成员改型)。编辑器模式先向工程外导出当前 `.stru`，在工作区 `changes.json` 的 `operations` 填入操作。下例中的 `$registration` 是同一 PID 下关闭工程时捕获的登记基线。打开工程和结构体标签后，执行预检，再显式保存。

```json
{"schema":1,"operations":[{"op":"set","name":"Samples","field":"data_type","expected":"INT[4]","value":"ST_Sample[2,3]"}]}
```

```powershell
python -B $bridge table-export "$nativeStructure" --workspace "$work"
# 将操作写入工作区的 changes.json
python -B $bridge table-editor-edit "$work" --project "$project" --table "$structure" --pid $pidValue --project-registration-baseline "$registration" --dry-run
python -B $bridge table-editor-edit "$work" --project "$project" --table "$structure" --pid $pidValue --project-registration-baseline "$registration" --experimental --save --backup-root "$backups"
```

预检的 `declaration_type_changes` 列出各成员的旧类型和新类型。若类型调整涉及实例初值、数组索引或绑定地址，请检查具体使用处。

## 新版 FB／FC 标量声明和已有字段

AutoShop V4.12.0.3 已验用 `editor-variables` 批量新增 BOOL／INT。FB 可同时设置已有标量初值和注释。FC 可修改已有注释及已支持的数值类别、类型，新增一律传 `initial_value:null`。FC 声明区仅显示表头时在已识别的布局中自动展开。

先在已打开的目标标签用 `editor-read` 核对当前值和原生哈希，写入独立的 `schema:1` 操作清单。下例分别给出两个对象的操作片段。

```json
{"schema":1,"operations":[{"op":"add","name":"iLocal","category":"VAR","data_type":"INT","initial_value":"23","comment":"局部值"},{"op":"set","name":"iCounter","field":"initial_value","expected":"0","value":"5"}]}
```

```json
{"schema":1,"operations":[{"op":"set","name":"iLocal","field":"category","expected":"VAR","value":"OUT"},{"op":"set","name":"iLocal","field":"data_type","expected":"INT","value":"REAL"}]}
```

```powershell
python -B $bridge editor-variables --project $project --program $program --pid $pidValue --changes "$artifacts/variables-changes.json" --expect-sha256 $nativeHash --dry-run
python -B $bridge editor-variables --project $project --program $program --pid $pidValue --changes "$artifacts/variables-changes.json" --expect-sha256 $nativeHash --experimental --save --backup-root $backups
```

保存回执中的 `native_validation` 为 `exact` 时，原生元数据与候选一致。`fb_archive_62_normalized` 表示已观察的 FB 内层 6.1 到 6.2 转换。`fc_zero_line_table_normalized` 表示已观察的 FC 6.2 全零字段行表刷新。两类保存变化均核对正文、所请求的字段及其余受保护字节。需要确认工程加载和可编译性时，关开后重新读取并执行独立编译。

声明格被窗口右缘裁切时，Bridge 读取水平滚动范围，滚动后重新核对精确行、列和原值，再选择可见单元格。水平位置不能前进、单元格确实隐藏或声明区折叠时，CLI 会给出具体原因并停在当前阶段。

### 调整已有 LiteST FB／FC 局部变量容量

AutoShop V4.12.0.3 Easy522 的 6.2 LiteST FB／FC 已观察布局支持在原 `VAR`、`IN`、`OUT`、`INOUT` 行调整 `STRING<n>` 容量以及一维 `INT[n]`、`REAL[n]` 长度。数组保持原元素类型，FB 数组要求空原生初值。`expected` 与 `value` 填明确的完整类型。FB 的 STRING 实际变长或变短时都会清空原初值，FC 沿用无独立初值列的原生记录。预检在 `declaration_type_changes` 回显原类型、新类型和初值变化。接口项另列方向和调用检查提示。若 `initializer_cleared` 为 true，先核实原初值是否需要另行重设。调用点与实例绑定不会随容量自动更新。

```json
{"schema":1,"operations":[{"op":"set","name":"sLocalCaption","field":"data_type","expected":"STRING<12>","value":"STRING<24>"},{"op":"set","name":"arLocalBuffer","field":"data_type","expected":"REAL[8]","value":"REAL[3]"}]}
```

打开目标标签后，用 `editor-variables --dry-run` 核对名单，再用 `--experimental --save` 保存。保存后核对整份声明及正文，重开工程后另行编译。文件直改使用同样的操作，放入对应 `.FB` 或 `.FC` 目标的 `variable_operations`。[文件用法](offline-editing.md#原位调整-litest-fbfc-局部变量容量)

### 编辑器原位改名 LiteST FB 声明

在已打开的 LiteST FB 使用 `set name`。清单内按操作顺序解析，旧名和 `expected` 填当前精确名称，`value` 填新名。声明顺序、类别、类型、初值和注释均保留。下例可保存为 `rename.json`。

```json
{"schema":1,"operations":[{"op":"set","name":"Y1Cmd","field":"name","expected":"Y1Cmd","value":"AxisOneCmd"}]}
```

沿用上面的 `editor-variables` 预检及保存命令，将 `--changes` 指向 `rename.json`。有闭态登记基线时，给读取、预检和写入均传 `--project-registration-baseline`，并使用读取返回的原生哈希。省略 `--save` 仅提交到编辑器缓冲。保存后回执含目标哈希、改名明细、正文中经核对的替换次数及备份清单。移交给 AutoShop 编译前，处理调用方和实例初值键。

V4.12.0.3 Easy522 实测 AutoShop 会同步当前 FB 正文中的端口引用。调用方与 FBI 初值键保持旧名，需要另行提交。需要一份计划同时修改明确指定的调用方和识别到的实例初值键时，使用[闭态改名](offline-editing.md#原位改名-litest-fb-声明)。

### 编辑器原位改名 LiteST FC 声明

在已打开的 LiteST FC 使用同样的 `editor-variables` 与 `set name`。预检核对精确旧名、项目及原生哈希。提交后核对 FC 正文中实际变化的完整标识符，保留注释、字符串、声明行顺序及原生记录。显式添加 `--save` 落盘。已验 V4.12.0.3 Easy522 的 `INT` 输入与输出，AutoShop 会同步本体正文，具名调用方与 FCI 持久记录保持。需要更新调用方时使用明确正文补丁，或从原始基线执行[同批闭态改名](offline-editing.md#原位改名-litest-fc-声明)。

### 编辑器原位改名 LD 型 FB 声明

向已打开的 LD FB 提交独立的 `set name` 批次。预检 `--dry-run` 回显受影响的触点、线圈和图元 ID。正式运行必须带 `--experimental --save`，因为 AutoShop 在单元格提交时可能先持久化图元和部分声明。Bridge 在第一次提交前备份，逐项回读磁盘状态，并在显式保存后核对全表、图元、网络和连接。

回执 `rename_scope.native_changes_may_precede_save` 和各项 `native_state` 记录实际阶段。若已识别的 `steps.dat` 编译缓存被 AutoShop 移除，回执单列。存在仍用旧引脚名的独立 LD 调用方时，可在关闭工程后使用[调用引脚名修复](ladder-writing.md#更新已改名的调用引脚)。也可以从原始基线用[文件直改](offline-editing.md#原位改名-ld-型-fb-声明)同批完成。

### 在 LD FB 的编辑器中新增本地实例

AutoShop V4.12.0.3 Easy522 的 LD FB 声明表可添加本地 LiteST FB 实例。类型名使用工程中准确登记的 6.2 LiteST FB 名，类别使用 `VAR`，初值传 `null`。使用真实类型选择器，并在保存后核对原生类型码 256 和空初值。AutoShop 可将 `FB_SimpleCycle` 保存为 `FB_SIMPLECYCLE`。调用和导入能识别这两种已观察的原生拼写。

```json
{"schema":1,"operations":[{"op":"add","name":"localCycle","data_type":"FB_SimpleCycle","category":"VAR","initial_value":null,"comment":""}]}
```

工程处于关闭状态时可先捕获项目登记基线，再打开工程和宿主 LD FB 标签。以 `declarations-read` 返回的磁盘摘要作为 `$nativeHash`。`$registration` 是这次会话的直接 HCP 登记基线。

```powershell
python -B $bridge editor-variables --project $project --program $program --pid $pidValue --project-registration-baseline $registration --changes "$artifacts/local-instance.json" --expect-sha256 $nativeHash --dry-run
python -B $bridge editor-variables --project $project --program $program --pid $pidValue --project-registration-baseline $registration --changes "$artifacts/local-instance.json" --expect-sha256 $nativeHash --experimental --save --backup-root $backups
```

空表在写入阶段通过首行的 BOOL 默认项进入类型选择器。预检阶段保持表和磁盘不变。正常保存返回 `variables_saved` 并记录唯一备份，回执同目录的 `native_added_variables.json` 给出原生声明明细。再用 `declarations-read` 核对完整声明。需要画入实际调用时，使用[梯形图本地实例接线](ladder-writing.md#在-ld-fb-内接入本地实例调用)。

## LiteST FB 的厂商结构输入

AutoShop V4.12.0.3 已验 `_sMCAXIS_INFO`。在已打开的目标工程中，给 `--system-definitions-dir` 传当前运行的 AutoShop 安装下的 `xml` 目录。Bridge 核对模型、安装定义、目标原生哈希及实际选择器。初值由 AutoShop 生成，清单中的 `initial_value` 使用 `null`。

```json
{"schema":1,"operations":[{"op":"add","name":"Axis","data_type":"_sMCAXIS_INFO","category":"IN","initial_value":null,"comment":"轴输入"}]}
```

```powershell
python -B $bridge editor-variables --project $project --program $program --pid $pidValue --changes "$artifacts/axis-editor.json" --expect-sha256 $nativeHash --system-definitions-dir $definitions --open --dry-run
python -B $bridge editor-variables --project $project --program $program --pid $pidValue --changes "$artifacts/axis-editor.json" --expect-sha256 $nativeHash --system-definitions-dir $definitions --open --save --experimental --backup-root $backups
```

新建后核对 `vendor_system_types`、`system_type_selector_verified` 和原生文件 SHA-256。没有 `--save` 时遵循现有缓冲工作流。编译与重开独立验收。工程已关闭或需从已保存样本复用原生默认值时，见[离线用法](offline-editing.md#litest-fb-的厂商结构输入)。

## 新版全局变量表的编辑器读取及注释

在 AutoShop V4.12.0.3 打开身份明确的工程。若需显式登记基线，先在工程关闭时[捕获登记](project-registration.md)，再在同一进程中打开同一路径的工程。目标表需处于干净状态。首次读取可用 `--open` 定位对象。遇到已观察的稀疏显示，Bridge 通过有界视图滚动让 AutoShop 补出字段，随后核对整表。

大型主 GVT 已验 5,048 个物理行中的 50 条全局声明。`table-editor-read` 分段访问控件，补读离屏根的长度和 ID，并复核声明顺序及字段。输出的 `grid_read.root_field_readback` 列出实际补读的行。读取可能滚动表格，不会选中单元格、编辑值或保存。`table-editor-edit` 对大型表的已有注释、初值和保持字段使用同一套物理定位。使用原生表导出的 `changes.json` 和准确旧值。REAL 初值的旧值应写原生文本，例如 `"0"`，即使编辑器显示 `0.000000`。`retention` 的旧值和新值写 JSON 布尔值。若 AutoShop 将目标的分配地址清空，保存回执用 `native_allocation_updates` 报告实际变化。保存流程先建立唯一备份，再定位实际单元格、确认原值、写入、核对整表和保存的原生文件。

先用 `table-export` 将目标原生 GVT 导出到新的 `$tableWork`。在该工作区的 `changes.json` 中按界面和原生均已核对的名称、旧注释和新注释提交一项操作。

```json
{"schema":1,"operations":[{"op":"set","name":"RecipeIndex","field":"comment","expected":"原注释","value":"新注释"}]}
```

```powershell
python -B $bridge table-editor-read --project $project --table $tableName --pid $pidValue --project-registration-baseline "$artifacts/registration.json" --open --output "$artifacts/table-before.json"
python -B $bridge table-editor-edit $tableWork --project $project --table $tableName --pid $pidValue --project-registration-baseline "$artifacts/registration.json" --dry-run
python -B $bridge table-editor-edit $tableWork --project $project --table $tableName --pid $pidValue --project-registration-baseline "$artifacts/registration.json" --experimental --save
```

`table_editor_saved` 表示已经显式保存并核对原生文件。对于已观察的混合布局，`comment_readback` 可列出保存前后两次完整读取、实际旧缓存与目标行注释。需再次写入时，从刷新后的登记和表格基线重新预检。遇到缓存不一致时，可按授权关闭并重开工程，再用普通读取核对磁盘与界面。编译使用独立命令。

### 已有标量初值与保持属性

V4.12.0.3 已验空 GVT 首个 REAL、短 `STRING<12>` 和已有 REAL 初值修改。REAL 的可见值和 F2 编辑框可把 `1.25` 显示成 `1.250000`。请求中的 `expected` 填实际原生旧文本 `1.25`。Bridge 核对实际编辑框的可见旧值，并逐字核对写后的隐藏及原生值。

用相同的 `table-editor-edit` 和 `changes.json` 工作区。初值的 `expected` 和 `value` 写原生字符串。保持的 `expected` 和 `value` 用 JSON 布尔值。编辑器中的位值按真实选择器核对。

```json
{"schema":1,"operations":[
  {"op":"set","name":"RecipeIndex","field":"initial_value","expected":"0","value":"1"},
  {"op":"set","name":"RecipeStore","field":"retention","expected":true,"value":false}
]}
```

已实测 INT／BOOL 初值批量保存，以及一个标量、一个结构和一个结构数组的保持批量保存。`initial_value_readback` 与 `retention_readback` 可给出两次真实帧和缓存差异。AutoShop 清空本次保持编辑目标的分配地址时，`pending_allocation_names` 与 `native_allocation_updates` 列出受影响项。保存原生地址为 `0xFFFFFFFF`，重开后显示为空，留待 AutoShop 分配。整表仍核对其他字段和值。关闭工程时设置保持属性的文件直改入口见本页「已有全局变量的掉电保持」。

## 新版 FB 实例成员初值

AutoShop V4.12.0.3 Easy522 已验在 FBI 工具箱中读取和保存项目 FB 实例的直接 BOOL、INT 成员。工程关闭时捕获本次会话的直接登记，再用同一进程打开准确的工程。下例在目标窗口处于前台时执行，`$table` 为准确登记表名，`$nativeHash` 取读取回执的 `native_sha256`，`$registration` 为本次登记基线。

```powershell
python -B $bridge instances-editor-initial-read --project $project --pid $pidValue --table $table --instance fbSimpleCycle --project-registration-baseline $registration --open
python -B $bridge instances-editor-edit --project $project --pid $pidValue --table $table --changes "$artifacts/fbi-init.json" --expect-sha256 $nativeHash --project-registration-baseline $registration --dry-run
python -B $bridge instances-editor-edit --project $project --pid $pidValue --table $table --changes "$artifacts/fbi-init.json" --expect-sha256 $nativeHash --project-registration-baseline $registration --experimental --save --backup-root "$artifacts/backups"
```

```json
{"schema":1,"operations":[{"op":"set","name":"fbSimpleCycle","field":"initial_value","member":"EnableCmd","expected":"OFF","value":"ON"}]}
```

保存回执返回原生初值串。需要确认跨会话持久性时，关闭后重新捕获登记，再重开读取同一实例。本机新版已通过 `--physical-select` 读取直接 BOOL 成员，该选项会移动鼠标并单击指定实例。遇前台丢失时按回执确认实际写入阶段，避免重放一次可能已派发的修改。复杂嵌套和数组路径以对应版本的已验范围为准。

需要修改内部 FB 成员时，读取命令可重复传 `--member-path`，例如 `--member-path innerRates.ProbeText --member-path innerRates.nestedRates.ProbeDepth`。编辑清单中的 `member` 也用相对于根实例的同一路径。V4.12.0.3 Easy522 已验在一批中写入 DINT `-250000`、REAL `1.250000`、STRING<20> `Stage Ready` 及两层内部 FB 的 INT `37`。`expected` 取工具箱的当前显示值，REAL 按本次显示精度传值。嵌套 STRING 在原生聚合初值里直接保存文本，预检接受可打印文本并拒绝逗号和括号。含嵌套 STRING 的批次可直接显式保存，也可省略 `--save` 写入草稿，再通过 `editor-save-plan --fbi-initial-instance` 和 `editor-save-apply` 选择保存。数组路径仍待验证。

新版未分配实例从默认状态首次保存初值时，AutoShop 可能刷新该实例的原生标记。指定实例的成员值先由工具箱回读确认，再核对完整 FBI 文件与非目标源文件。`instances-editor-edit` 的 `native_flag_refresh` 列出发生此变化的实例。平面标量及已登记项目 FB 下的受支持嵌套标量初值可用 `editor-save-plan --fbi-initial-instance` 选择保存。嵌套叶可先用 `instances-editor-edit` 修改缓冲。清单保存按实际工具箱展开并绑定整棵已支持的实例树。[清单保存](source-editing.md)

## s33本地修订：FBI初值分页与显式成员路径

本地修订`2026-11-02.s33 / CLI1.03`：开发CLI支持工具箱初值完整稀疏分页、显式结构／FB祖先路径展开与限定标量叶编辑；公共service35签名及包外90案例保持，物理选择为显式opt-in。

仅FBI初值读取`instances-editor-initial-read`和初值编辑`instances-editor-edit`接受显式`--physical-select`；默认仍沿旧targeted选择路径。调用方可在需要时自主选择此分支：它会真实移动系统鼠标指针并单击目标声明行，具有焦点／选择与指针位置副作用，不能由普通读取请求静默启用。同一显式action可按完整声明checkpoint有界滚动到目标，准备按observe／reveal_one分次执行，每call至多一次滚动，每次双完整names／目标11列checkpoint并留真实receipt；Python最多64次reveal请求、129次prepare helper调用，必须收到真正末次observe可见回执，不补假观察；随后仍严格核前台窗口、point owner、进程／工程／目标身份、按键／修饰键未按下、未保存内容和完整CAS；最多一次输入派发，不自动重试，也不自动恢复指针。其资格仅为本机Windows与AutoShop V4.11.0.5实际已验布局，不推广其他显示／DPI／软件版本；其他adapter和默认glyph范围不扩。

读取沿`instances-editor-initial-read`，重复`--member-path`给相对于实例根的点分路径；不包含实例名前缀，不接受ARRAY索引。仅显式请求的结构／FB祖先展开；已观察名称格glyph相对偏移为第1层19、第2层32，更深自动展开待验证。示例使用调用方已核对的`$bridge/$project/$table/$pidValue`与输出目录：

```powershell
python -B $bridge instances-editor-initial-read --project $project --table $table --instance DemoInstance --pid $pidValue --physical-select --member-path input.enabled --member-path output.count --output "$artifacts/initial.json"
```

每页最多64个物理slot，完整集合读取两遍并精确比较；它不是原子快照。保留每行七字段及物理索引，只将七列全空且行／名称格高度同时为1的已识别slot作为占位；屏外有名行保留，不按INVISIBLE过滤。每页核根、表头、数量和边界，集合、路径、活动编辑控件或未知布局变化即停止。展开及选择每步最多一次派发，失败或不确定派发后不自动重试。

叶编辑沿已有`instances-editor-edit`，每项使用`field:"initial_value"`及明确`member/expected/value`。嵌套叶类型限定BOOL／INT／DINT／REAL，本批实际原生叶类型为`BOOL／DINT／INT`；原有平面标量资格保持其原边界，不据本批扩展。全部请求路径在写前预展开，逐项核完整集合、全部七字段及累计预期，保留身份／CAS／唯一备份及保存前后完整回读。正常编辑原生初值由IDE序列化，原生全文与UI值独立核对，不从隐藏预览构造或解析未知初值格式。

`--physical-select`不替代修改授权：编辑仍须显式`--experimental`，保存还须显式`--save`；这不自动关开整个工程、编译或操作PLC。逐文件和跨程序保护不承诺跨文件原子事务。本批没有新增文件模式能力或service签名。阶段结果见[验证说明](validation.md)，完整软件及ZIP结论留在包外真实回执。

## s32历史本地修订：FC已有类别与数值标量类型

本地修订`2026-11-01.s32 / CLI1.03`。FC已有声明可明确修改`category`或`data_type`：输入记录原生类型CString须为空，类型限BOOL／INT／DINT／REAL，原类别须已识别；新类别限VAR／IN／OUT／INOUT，新类型限上述四种。正常界面独立对照仅VAR→OUT、INT→REAL，其余组合仅合成检查。

文件与编辑器两模式的保存、跨会话完整六列／正文／原生回读已完成；组合编译于`2026-11-01 21:57:37`、恢复编译于`2026-11-01 22:13:13`各显示0错误／9588行。最终67份原件、独立59份源码及192文件集合和全部SHA均精确恢复，关闭观察与严格停止分别留证。FBI嵌套路径仅布局观察，尚未实现。

完整软件测试及ZIP最终结果只由随后包外真实回执提供；本段不预填测试总数、包数量或构建结论。不安装、不远端发布。阶段范围见[验证说明](validation.md)。

目标须为输入原来已有声明，逐操作精确核对`expected`；同批新增行不能随即用这两个字段修改。请求仅有`op/name/field/expected/value`，不加`initial_value`或保持字段。只替换已请求DWORD，其他两尾未知值、原名称／注释、其他记录、正文／行表和外壳保持。未知类型码／类别、非空类型CString以及STRING／BYTE／IP／命名类型／ARRAY换型均停止；不提供改名、返回类型或FCI编辑，也不做业务引用同步。

方法一在既有offline工作流的changes.json中：

```json
{
  "schema": 1,
  "targets": [
    {
      "file": "CalcDemo.FC",
      "variable_operations": [
        {
          "op": "set",
          "name": "localFlag",
          "field": "category",
          "expected": "VAR",
          "value": "OUT"
        },
        {
          "op": "set",
          "name": "counter",
          "field": "data_type",
          "expected": "INT",
          "value": "REAL"
        }
      ]
    }
  ]
}
```

方法二使用独立editor-variables清单：

```json
{
  "schema": 1,
  "operations": [
    {
      "op": "set",
      "name": "localFlag",
      "field": "category",
      "expected": "VAR",
      "value": "OUT"
    },
    {
      "op": "set",
      "name": "counter",
      "field": "data_type",
      "expected": "INT",
      "value": "REAL"
    }
  ]
}
```

示例名称与目标文件须换成当次准确身份；原variables.json保持只读。方法一闭工程并重新导出完整基线，写入后重新加载整个工程；方法二须当前会话与无未保存内容，保存后旧登记基线失效。两入口均保留并发CAS、唯一备份、全部定义冻结及完整整表／正文／原生回读；业务语义由调用者处理并交AutoShop编译检查。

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

### 默认、特殊注释与请求表达

FB引用准确登记的`ByteIpData[2]`或`ByteIpData[2,3]`时，四类别均明确`initial_value:null`。结构ARRAY中BYTE成员的已观察默认为`0`，IP为`192.168.1.0`；这些值由受保护的默认构造生成，不填成顶层字符串。普通结构沿独立成员注释模板，不套用ARRAY的值/注释模板。

结构定义中正常IDE保存的成员注释可包含已观察括号、逗号和冒号；原生编码后的comment用于相应普通/ARRAY模板并保留原字节，不解码后再写回。原生03/04/05属于本批新增已观察成员注释profile，06沿既有profile；这与FB ARRAY变量自身注释的01/02/05显示映射不同。FB新增仅提交`initial_value:null`，自动读取已冻结定义的raw注释并沿已验模板生成，不手拼复杂初始化串。既有STRU注释编辑仍沿导出raw的`expected`/`value`契约；适配器负责可见转换及保存后raw核验，调用者不自行归一化导出值。未知literal profile继续拒绝。含实际字面分隔符的未识别原生comment、未知控制字符、TAB或未配对CR/LF仍拒绝；不提供通用注释编码器，不推定FC/GVT或其他未知布局。

普通结构隐藏初值可能规范成员大小写并省略部分原生内容；原生全文、隐藏值和预览分别记录，仅在完整限定profile下核对，不清洗raw快照来制造相等。

```json
{"schema":1,"operations":[
  {"op":"add","name":"localData","data_type":"ByteIpData[2]","category":"VAR","initial_value":null,"comment":""},
  {"op":"add","name":"inputGrid","data_type":"ByteIpData[2,3]","category":"IN","initial_value":null,"comment":""},
  {"op":"add","name":"outputData","data_type":"ByteIpData[2]","category":"OUT","initial_value":null,"comment":""},
  {"op":"add","name":"inoutGrid","data_type":"ByteIpData[2,3]","category":"INOUT","initial_value":null,"comment":""}
]}
```

示例名称是合成占位，须替换为准确登记的真实定义。方法二使用operations清单；文件模式将同样操作放入schema1/targets对应FB的variable_operations，再执行offline-export/check/build/apply。不修改只读导出表，不混合删除与新增事务。

## BYTE/IP ARRAY与普通结构引用（s27历史本地候选）

s27历史本地候选为`2026-10-31.s27 / CLI1.03`，仅本地校验，不安装或远端发布；s26/s25原交付及验证记录保留，实际安装/公开仍s24。具体原生、软件验证和编译结果以包外本批最终回执为准，资源数量与完整性以实际manifest和check_bundle为准。

两种模式支持BYTE与IP元素的一/二维ARRAY，在LiteST FB、FC、STRU直接成员及GVT分别沿各宿主独立profile执行；例如`BYTE[2]`、`BYTE[2,3]`、`IP[2]`、`IP[2,3]`。另支持准确登记、含BYTE/IP成员的扁平结构普通引用：FB VAR/IN/OUT/INOUT与GVT。继承s26直接标量及s25既有ARRAY范围，不重复把旧能力列为本批新实现。

新ARRAY和普通结构引用均明确`initial_value:null`；STRU成员仅op/name/data_type/comment，没有category或initial_value。FC保留独立三尾字段且没有原生初值，不由此开放FC普通结构引用。FB数值ARRAY和GVT ARRAY沿已观察空原生默认，普通结构FB注释默认与GVT空原生默认分开核对；实际隐藏值、预览及原生串各自完整读取，不从位长、预览或标量IP默认值推算数组布局。

以下使用合成名称；结构根须替换为当次准确登记、定义哈希已冻结的现有类型，不因示例创建新对象。FB的editor-variables使用独立operations清单：

```json
{"schema":1,"operations":[
  {"op":"add","name":"byteSamples","data_type":"BYTE[2]","category":"VAR","initial_value":null,"comment":"Byte array"},
  {"op":"add","name":"ipMatrix","data_type":"IP[2,3]","category":"INOUT","initial_value":null,"comment":"IP array"},
  {"op":"add","name":"resultData","data_type":"ByteIpData","category":"OUT","initial_value":null,"comment":"Registered flat structure"}
]}
```

GVT的table-editor changes.json不带category，仍明确null：

```json
{"schema":1,"operations":[
  {"op":"add","name":"globalBytes","data_type":"BYTE[2,3]","initial_value":null,"comment":"Byte matrix"},
  {"op":"add","name":"globalIps","data_type":"IP[2]","initial_value":null,"comment":"IP array"},
  {"op":"add","name":"globalData","data_type":"ByteIpData","initial_value":null,"comment":"Registered flat structure"}
]}
```

STRU直接成员没有独立初值字段：

```json
{"schema":1,"operations":[
  {"op":"add","name":"byteValues","data_type":"BYTE[2]","comment":"Byte member array"},
  {"op":"add","name":"ipValues","data_type":"IP[2,3]","comment":"IP member array"}
]}
```

FC只使用ARRAY项，保留四类别及initial_value:null。方法一把对应operations放入既有offline schema1 targets的variable_operations；删除仍独立事务，不与add/set混单。方法二沿既有正常选择器、显式保存及完整回读，不新增自动关开工程、编译或PLC权限。

含BYTE/IP标量成员的结构ARRAY默认构造、未知nested默认、三维、显式上下界、FB元素ARRAY及任意显式复杂初始化不由本批开放。保留准确类型/登记、定义哈希、未保存状态、并发、唯一备份、原记录/正文/不透明字节、完整回读和非目标保护；写出、保存、重开回读及编译分别记证。EtherNet/IP导出标签等工程配置对成员类型另有语义限制，声明格式受支持不等于所有网络对象均可编译；语义交AutoShop编译检查，不自动更改业务网络配置，也不通过猜地址、改UI映像或修改缓存绕过完整回读。

源码契约1.2.0/r38、77合成案例/35公共签名在包外维护，不在portable包内；合成验证不代替原生保存、持久回读或编译验收。

### FB ARRAY注释：原生串与界面显示

正常IDE保存FB ARRAY注释时，已观察0x01/0x02/0x05分别表示界面上的`[`/`]`/`,`。文件/原生变量快照中的`comment`保留原串，编辑器完整回读使用实际显示文本；新增保存后的核验按此限定映射比较，不改写原文件中的raw串，也不把预览填作原生内容。向editor-variables提交新增清单时，`comment`使用正常可见文本，例如`"IP[2,3] probe"`；不要把raw控制字符直接复制到编辑器请求来凑匹配。本轮仅覆盖已观察FB ARRAY读取显示与新增保存回读，不新增通用comment set转义写入规则；其他宿主、普通类型和未知控制字符不由该映射扩展。

以下s26/s25及更早内容保留各自历史范围；旧限制仅由上述明确新范围细化，旧成功不追认为s27成功。

## s26历史：BYTE/IP直接声明

该历史本地修订为`2026-10-31.s26 / CLI1.03`，不安装、不云端发布；本地s25已完成并保留历史证据，实际安装/公开仍为s24。具体原生、软件验证和编译结果以包外本批回执为准，资源数量与完整性以实际manifest和check_bundle为准。

BYTE原生类型码8192、IP4096，IDE默认分别为`0`和`192.168.1.0`；GVT位长8/32。FB VAR/IN/OUT及GVT用明确字符串初值，FB INOUT及全部FC用JSON null；FC没有原生独立初值字段，STRU直接成员没有category/initial_value。IP沿已观察ATL文本控件写入并完整回读原文，不转换为推算地址。共享descriptor不开放BYTE/IP ARRAY或含这些成员结构的默认构造，未知复杂默认串仍准确报告未实现。两模式使用各自原有清单，不修改只读变量/表快照，不新增业务引用同步。FB editor-variables及FC清单使用schema/operations；GVT table-editor使用changes.json。

```json
{"schema":1,"operations":[
  {"op":"add","name":"localByte","data_type":"BYTE","category":"VAR","initial_value":"165","comment":"Byte value"},
  {"op":"add","name":"peerIp","data_type":"IP","category":"INOUT","initial_value":null,"comment":"IP reference"}
]}
```

FC使用相同字段但全部initial_value为null；GVT不带category，BYTE/IP初值仍为明确字符串。STRU成员仅op/name/data_type/comment。方法一将相应operations放入既有offline schema1 targets中对应文件的variable_operations，继续闭工程、准确登记、全部基线和唯一备份保护；方法二仍须准确会话、无未保存内容、逐字段完整整表及保存后原生回读。

源码契约r37/73案例/35签名位于包外，不随portable包交付；限定原生验收与最终软件结果不从合成案例推定。

## ARRAY新增（开发）

本节ARRAY范围已随s25本地完整包完成限定验收，s26候选沿用；实际安装/公开仍为s24，不能仅凭CLI1.03使用本节或修改旧安装清单取得能力。沿原命令、schema1清单和工程保护，不新增业务同步接口。四宿主BOOL/INT/DINT/REAL、STRING默认128/20及已登记结构元素一/二维均取得正常保存样本；16组配对/42条新增记录已整文件exact。s25正式两模式保存、持久回读、候选及恢复编译、限定关闭对照已有历史证据；s26限定原生验收及最终软件结果见包外本批回执，不能混用批次。

`data_type`使用准确AutoShop文本，如`INT[3]`、`INT[3,2]`、`STRING<20>[2,3]`、已登记结构`FlatData[2]`。一/二维分别为`Element[n]`/`Element[n,m]`，不写`Element[n][m]`，不将未观察的显式上下界或其他语法自行换算。新ARRAY默认初始化必须显式JSON null，表示按各宿主已观察原生/IDE默认生成，不是统一写入字符串`"0"`或预览`"..."`；结构元素FB默认串可非空，与数值/STRING空默认不同。STRU成员只用op/name/data_type/comment，不带category或initial_value。

FB的editor-variables清单示例；FC沿同样schema/operations及四类别、null初值，具体类别/类型组合按本次宿主profile预检。若加入结构数组，FlatData须替换为当次已登记、准确可读的根定义：

```json
{"schema":1,"operations":[
  {"op":"add","name":"samples","category":"VAR","data_type":"INT[3]","initial_value":null,"comment":"Numeric array"},
  {"op":"add","name":"labels","category":"VAR","data_type":"STRING<20>[2,3]","initial_value":null,"comment":"Text array"},
  {"op":"add","name":"states","category":"VAR","data_type":"FlatData[2]","initial_value":null,"comment":"Registered structure array"}
]}
```

```powershell
python -B $bridge editor-variables --project $project --program $program --changes "$artifacts/array-variables.json" --expect-sha256 $nativeHash --experimental --save
```

GVT先table-export到新工作目录，再仅编辑其changes.json；结构成员用同一schema/operations，但去掉initial_value和category：

```json
{"schema":1,"operations":[
  {"op":"add","name":"matrix","data_type":"INT[3,2]","initial_value":null,"comment":"Global matrix"},
  {"op":"add","name":"labels","data_type":"STRING<128>[2]","initial_value":null,"comment":"Global text array"},
  {"op":"add","name":"states","data_type":"FlatData[2,3]","initial_value":null,"comment":"Registered global structure array"}
]}
```

```powershell
python -B $bridge table-editor-edit $tableWork --project $project --table $tableName --open --experimental --save
```

STRU开发changes.json例子（仅声明成员，不是手写初始化）：

```json
{"schema":1,"operations":[
  {"op":"add","name":"textRows","data_type":"STRING<20>[2,3]","comment":"String array member"},
  {"op":"add","name":"states","data_type":"FlatData[2,3]","comment":"Registered structure array member"}
]}
```

GVT结构元素使用准确登记根定义和独立空原生初值，正常保存样本及整文件对照已取得；不能把FB数组的值/注释默认模板套入GVT。上述FlatData均为调用者已有根定义示例，不在同批编辑正在引用的结构根后仍按旧定义生成数组。

文件模式沿[offline系列](offline-editing.md)的schema1/targets/variable_operations，不编辑只读快照；上述operations分别放入准确目标的variable_operations。两种方式是替代路径，不对同一新名称重复执行。正文/调用由AI通过既有source_file机制显式组织，不自动更新引用；语法及业务语义交AutoShop编译。

裸STRING数组采用正常长度默认128：原生完整描述保留`STRING<128>[2]`，实际UI可显示`STRING[2]`；明确20二维为`STRING<20>[2,3]`。四宿主已有各自正常样本，保存时分别核容量、维度和UI别名，不能因裸显示丢掉128、伪造容量或按预览补原生值。正常元素选择及长度流程由适配器执行；调用者按实际类型和默认值请求，不需自行操纵内部控件。结构元素按准确登记根定义生成各宿主默认值，不将FB数组的值/注释模板套为普通结构默认串或递归业务证明。

表结果可选`array_type_verification`区分verified与partial，`verified_names`列已核类型，`unverified_native_fields`带name/fields/error_code/error_context。旧未知trailer等字段明确诊断，不把未解释内容称作已验证；读取时有未解释字段可返回`displayed_fields_match_native:false`。旧记录/不透明字节和UI快照仍冻结，无关旧数组不递归阻断已支持目标；新目标元素、维度或原生profile未知时停止。写前唯一备份、旧正文/记录、哈希/并发、完整回读及非目标保护不省略；部分完成后只读确认实际状态，按已知步骤续作，不重放新增。

GVT的展开树与左侧声明缓存可能重叠。开发适配器从实际完整frame核全部根/分支、身份和source/display映射；必要字段尚未绘制时只经正常界面选中/显示后重新读取，不用磁盘字段补UI，也不复用已消费的frame授权下一次编辑。本机关闭GVT标签相关OCX故障及本批限定观察顺序见[验证](validation.md)，未宣称根治；普通编辑命令不因此获得自动关开工程或退出应用的许可。

## 含REAL/STRING的扁平结构变量与FB接口（s24）

已登记的非空扁平结构可包含BOOL、INT、DINT、REAL及具有准确原生容量描述的STRING成员。结构定义的类型码与文本逐项匹配，STRING原生文本须为规范的`STRING<n>`；工具保留容量，不将2048类型码或裸UI显示当作完整描述。容量登记已统一类型识别，不再有旧四位数字白名单；本机正常IDE实际容量样本为20和128，不保证其他容量或目标PLC均支持。

FB四类别结构新增和GVT结构新增均传`initial_value:null`，由各自已观察profile生成默认记录。FB默认模板保留成员原顺序、注释及末项分隔规则；原生6/8分隔符和CRLF不清洗成显示文字。GVT原生初值为空串，与界面隐藏预览独立，不套FB模板、不写推算地址。CRLF真实保存证据为VAR补充样本，其他类别的CRLF目前为合成编码回归。ARRAY、嵌套、任意显式复杂值，以及初始化语法中的未知C0控制符、孤立CR/LF或`(),:`仍需独立profile；错误给出结构、成员、字段和实际值。正文、引用及多文件修改由调用AI组织，旧引用不阻断正常新增或改名，不增加自动业务同步接口。

**文件模式**使用新的offline工作目录，关闭整个目标工程后按[离线命令及完整保护](offline-editing.md#命令与路径)执行export/check/build/apply。将准确文件名和本次已登记类型替换下例中的`Controller.FB`、`Globals.gvt`、`FlatData`；声明不会自动插入正文：

```json
{"schema":1,"targets":[
  {"file":"Controller.FB","variable_operations":[
    {"op":"add","name":"stLocal","data_type":"FlatData","category":"VAR","initial_value":null,"comment":"Local structure"},
    {"op":"add","name":"stInput","data_type":"FlatData","category":"IN","initial_value":null,"comment":"Input structure"},
    {"op":"add","name":"stOutput","data_type":"FlatData","category":"OUT","initial_value":null,"comment":"Output structure"},
    {"op":"add","name":"stReference","data_type":"FlatData","category":"INOUT","initial_value":null,"comment":"Reference structure"}
  ]},
  {"file":"Globals.gvt","variable_operations":[
    {"op":"add","name":"stGlobal","data_type":"FlatData","initial_value":null,"comment":"Global structure"}
  ]}
]}
```

需要修改调用或引用时，由调用者另在适用目标指定`source_file`，或随后通过正文入口修改。全局名称在正文中需要`::`等作用域语法时同样由调用者组织并交编译；工具不会据声明自动推断或改写正文。

**编辑器模式**沿用`editor-variables`，从本次`editor-read`取得FB原生哈希，以新文件保存以下操作清单：

```json
{"schema":1,"operations":[
  {"op":"add","name":"stLocal","data_type":"FlatData","category":"VAR","initial_value":null,"comment":"Local structure"},
  {"op":"add","name":"stInput","data_type":"FlatData","category":"IN","initial_value":null,"comment":"Input structure"},
  {"op":"add","name":"stOutput","data_type":"FlatData","category":"OUT","initial_value":null,"comment":"Output structure"},
  {"op":"add","name":"stReference","data_type":"FlatData","category":"INOUT","initial_value":null,"comment":"Reference structure"}
]}
```

```powershell
python -B $bridge editor-variables --project $project --program $program --changes "$artifacts/flat-variables.json" --expect-sha256 $nativeHash --experimental --save
```

GVT先对准确表文件执行`table-export`，仅编辑该工作目录的changes.json；文件模式结构引用不改用旧table-check/build/apply：

```json
{"schema":1,"operations":[
  {"op":"add","name":"stGlobal","data_type":"FlatData","initial_value":null,"comment":"Global structure"}
]}
```

```powershell
python -B $bridge table-export $tableNative --workspace $tableWork
python -B $bridge table-editor-edit $tableWork --project $project --table $tableName --open --experimental --save
```

以上是两种可选执行方式，不对同一名称重复运行。空表及仅有复杂类型的表沿既有默认BOOL行与延后选择器预检；出现部分修改或未知状态先完整读取实际缓冲，按已完成步骤续作，不重放整批。身份、定义/原生哈希、未保存内容、唯一备份、完整回读及非目标保护保持。本修订的实际样本、组合编译和恢复范围见[验证记录](validation.md)，不把文件候选或合成测试当本次工程已编译。

## REAL与STRING直接声明新增（s23）

s23已交付2026-10-30.s23/CLI1.03/89文件，完整回归、包校验、指定安装及GitHub953c137逐文件一致。先核实际skill_revision与bundle_verified；同为CLI1.03不表示旧安装具有后续修订能力。

REAL和STRING沿用本页原命令及清单，不新增专用写入入口。文件模式用[offline系列JSON与完整保护](offline-editing.md)，编辑器用editor-variables或table-editor-edit；下表两种模式共用：

| 目标 | 类别与initial_value |
| --- | --- |
| 已登记LiteST FB | VAR/IN/OUT显式传原生初值字符串；INOUT必须null，由IDE已观察默认生成：REAL为`0.000000`，STRING为空原生串 |
| 已登记ST型FC | VAR/IN/OUT/INOUT均传null；FC没有初值/保持列 |
| 结构成员 | 仅op/name/data_type/comment，不带category或initial_value |
| GVT声明 | 显式初值字符串，不带category；空原生初值用`""` |

`data_type:"STRING"`采用本机正常定义字符串对话框的默认容量128，原生为`STRING<128>`；`STRING<20>`等明确容量使用同一描述识别。默认128的真实UI可显示裸STRING，明确20显示STRING<20>，保存核对分别保留真实UI和原生参数，不能据裸显示丢掉容量。工具不推算地址，也不把GVT的nBitLen显示当作可写原生字段。

STRING正常原生实测容量为20和默认128，不代表所有容量均已验。

文件候选对REAL初值如`"1.250000"`逐字保留，不用Python float格式化；编辑器对IDE显示和保存结果另做完整核对。非空STRING实测使用含双引号的PLC字面，JSON写成`"initial_value":"\"Bridge text\""`；双引号属于原生内容，工具不自动添加/删除引号。语法、容量及业务引用由调用AI和AutoShop处理，不新增业务正确性证明。

FB编辑器清单示例；REAL、STRING均支持四类别，INOUT仍为null：

```json
{"schema":1,"operations":[
  {"op":"add","name":"rLocal","category":"VAR","data_type":"REAL","initial_value":"1.250000","comment":"Real local"},
  {"op":"add","name":"sInput","category":"IN","data_type":"STRING<20>","initial_value":"\"Bridge text\"","comment":"Text input"},
  {"op":"add","name":"sOutput","category":"OUT","data_type":"STRING","initial_value":"","comment":"Text output"},
  {"op":"add","name":"rReference","category":"INOUT","data_type":"REAL","initial_value":null,"comment":"Real reference"},
  {"op":"add","name":"sReference","category":"INOUT","data_type":"STRING<20>","initial_value":null,"comment":"Text reference"}
]}
```

FC编辑器也用schema/operations，所有类别都不指定独立初值：

```json
{"schema":1,"operations":[
  {"op":"add","name":"rLocal","category":"VAR","data_type":"REAL","initial_value":null,"comment":"Real local"},
  {"op":"add","name":"sInput","category":"IN","data_type":"STRING<20>","initial_value":null,"comment":"Text input"},
  {"op":"add","name":"rOutput","category":"OUT","data_type":"REAL","initial_value":null,"comment":"Real output"},
  {"op":"add","name":"sReference","category":"INOUT","data_type":"STRING","initial_value":null,"comment":"Text reference"}
]}
```

结构/GVT仍先table-export，再编辑changes.json。结构示例：

```json
{"schema":1,"operations":[
  {"op":"add","name":"rValue","data_type":"REAL","comment":"Real member"},
  {"op":"add","name":"sLabel","data_type":"STRING<20>","comment":"Text member"}
]}
```

GVT示例：

```json
{"schema":1,"operations":[
  {"op":"add","name":"grValue","data_type":"REAL","initial_value":"1.250000","comment":"Global real"},
  {"op":"add","name":"gsLabel","data_type":"STRING<20>","initial_value":"\"Global text\"","comment":"Global text"}
]}
```

已有BOOL/INT/DINT和结构引用流程保持原profile；含REAL/STRING成员的扁平结构变量及FB接口按本页s24首节处理，不能由直接标量新增推定ARRAY、嵌套或任意复杂初值也已支持。两种模式都保留身份、未保存状态、基线、唯一备份、完整正文/整表回读及非目标保护，正文和多文件修改由调用AI组织。

## FBI已有实例编辑

名称、注释、初值是已有实例的正常set操作，不需要删除重建或先证明引用、类型和业务正确。先读准确FBI文件及本次SHA256；未实现的布局与字段应明确说明，不能靠放宽检查或编辑只读快照绕过。

**文件模式**：工程关闭后使用[offline系列](offline-editing.md#已有实例的名称注释和初值)，目标variable_operations中采用`{"op":"set","name":"fbTimer","field":"name","expected":"fbTimer","value":"fbTimerNew"}`；comment和initial_value同样指定准确旧字符串/新字符串。初值是完整原生串，清空用`""`，不是新增时的null。用`declarations-read`读initial_value_raw，不能把声明表隐藏栏当原生全文。保留记录顺序、类型、地址和其他元数据、其他记录及容器。文件模式不更新正文引用；由AI另列source_file或随后修改正文，不因旧引用尚在而阻止改名，编译检查语义。

**编辑器模式**：先读取实际工具箱成员值，使用返回的native_sha256和明确旧值。读取会选中实例并改变焦点/滚动，不编辑或保存。

```powershell
python -B $bridge instances-editor-initial-read --project $project --table $table --instance fbTimer --pid $pidValue --output "$artifacts/initial-before.json"
python -B $bridge instances-editor-edit --project $project --table $table --changes "$artifacts/fbi-fields.json" --expect-sha256 $nativeHash --pid $pidValue --experimental --save --backup-root "$artifacts/backups"
```

```json
{"schema":1,"operations":[
  {"op":"set","name":"fbTimer","field":"name","expected":"fbTimer","value":"fbTimerNew"},
  {"op":"set","name":"fbTimerNew","field":"comment","expected":"Old comment","value":"New comment"},
  {"op":"set","name":"fbTimerNew","field":"initial_value","member":"PT","expected":"0","value":"250"}
]}
```

操作按顺序执行，改名后使用新名称。pidValue取本次实际AutoShop PID，不用PowerShell自身的PID。modified=true只读反馈不授权保存或丢弃，写入前由用户处理已有未保存内容。方法二初值通过工具箱中当前已显示的成员路径操作；不把根行“...”当文本编辑，也不把整条原生字符串塞入成员值。完整原生串或尚未物化的嵌套成员可用文件模式；界面自动展开任意嵌套树未实现。BOOL使用实际ON/OFF选项，其他值交正常IDE控件处理。IDE可能规范成员顺序/大小写，保存后native_initializers返回实际原生全文；完整核对成员、FBI整表及非目标源文件。已有字段不要求递归解析类型定义，无关LD/结构未解析不阻断。大FBI表的完整界面校验可能花数分钟，可按任务选择文件模式。

正常IDE改名可能立即更新并保存引用，早于FBI目标保存；工具先保护全部原生源码及登记证据，reference_updates逐文件列出前后哈希和实际名称替换数。未更新的旧引用允许保留，不证明引用完整性。若软件实际改变了未支持的关联格式/元数据，则保留备份、报告停止及现场，不伪造元数据或盲目重试。`instances_fields_saved`与`instances_fields_saved_closed`表示已保存/完整回读，不代表已编译；`instances_updated_not_saved`仍可能已有IDE更新的引用，必须检查结果清单。

s18全局FBI项目FB实例文件新增走[offline系列](offline-editing.md#全局fbi项目fb实例s18)：准确FBI目标、add/name/data_type/initial_value:null/comment，无category，空表首项/第二项及批量同格式；正文由调用者另作目标组织。新记录不复制地址，未知双表布局明确拒绝，旧实例及两侧容器保持。

s17补齐内部VAR项目FB实例的文件新增：用[offline系列](offline-editing.md#fb内部项目fb实例s17)，现有variable_operations/add，category:VAR、initial_value:null、准确登记类型名；空表及批量同格式。IDE将FB类型文本大写，工具不构造传递初始化或地址，不同步业务正文。方法二已兼容这项实际显示规则，原记录及其他字段严格保护。

s16支持严格空GVT首项/第二项：标量使用下文普通add清单，结构initial_value:null，编辑器走table-editor-edit，文件模式走offline系列。空结构dry-run不创建行或备份，selector_preflight=pending_first_default_row；实际执行先核对IDE默认BOOL行并预检真实选择器。失败可能留已知未保存行，先完整回读，不重放。仅结构表也可继续追加；不改地址/前缀，不放宽未知空布局或登记资格。

已有结构成员改名支持field=name，使用[工程级改名与关联元数据](structure-renaming.md)。正文引用由AI另改并编译；table-apply不会只写结构后留下已知旧初值成员键。

[关闭工程离线开发](offline-editing.md)支持已识别的 ST、LiteST FB 和 FC 正文增删行，以及 FB 接口和 GVT 声明新增。正文与声明可以在同一离线请求中提交。用 `variable_operations` 指定声明操作。

s8明确删除走[声明删除](declaration-editing.md)的declarations-read/editor-declarations-delete或offline入口；不向本页旧编辑接口的清单添加delete。两模式不检查引用、不级联，完整性检查保留。窗口GVT读取已覆盖已观察的声明缓存/展开监视重叠布局，仍以实际窗口完整回读为准。

用户明确需要新建LiteST FB或结构时，可先检查`object-plan --help`和`object-create --help`，由软件正常界面创建，再走已登记对象编辑。计划要求完整工程/PID、名称、初始source-file或members-file、新output；只有显式save-project才保存工程登记。先plan再按计划create，失败可能已创建部分对象，不重放。s22未知HCPP可按[独立项目登记基线](project-registration.md)关闭捕获后显式给object-plan，object-create自动绑定plan内receipt；默认strict不变，旧正文registration-receipt不能授权创建。创建结果requires_project_registration_refresh时须正常关闭后直读HCP重捕；已执行save-project不循环保存或重建。捕获不自动关开、编译或操作PLC。

整理方式：AI 根据现有表与变量适配整理  
当前状态：限定操作；不把读到类型等同能写该类型  
最后更新：2026-10-31

所有示例沿用SKILL.md已设置的绝对路径和用户准确对象名。执行前读取当前表/正文/原生基线；从结果选取实际行，不把示例名称当目标。默认不保存，`--save`才保存，`--close`需配保存；dry-run不能自动打开标签。真实写入需已有用户授权且`--experimental`，每步检查结果。

## 方法一库与LD实例（s21限定验收）

目标宿主仍为已登记LiteST FB，全局实例为已识别严格FBI；LD只是被引用的类型，不编辑其图形。先按[offline系列](offline-editing.md)关闭目标工程、export冻结基线，再对以下changes.json执行check/build/apply。`ExampleLadderFB`替换为直接HCP中的准确登记原名称；s21已提供这些格式，先确认实际安装版本支持。

```json
{"schema":1,"targets":[
  {"file":"Controller.FB","variable_operations":[
    {"op":"add","name":"fbRiseFile","category":"VAR","data_type":"TRIG.R_TRIG","type_kind":"function_block","initial_value":null,"comment":"Library FB"},
    {"op":"add","name":"fbLadderFile","category":"VAR","data_type":"ExampleLadderFB","initial_value":null,"comment":"Registered LD FB"}
  ]},
  {"file":"Instances.fbi","variable_operations":[
    {"op":"add","name":"fbRiseGlobalFile","data_type":"TRIG.R_TRIG","initial_value":null,"comment":"Library FB"},
    {"op":"add","name":"fbLadderGlobalFile","data_type":"ExampleLadderFB","initial_value":null,"comment":"Registered LD FB"}
  ]}
]}
```

VAR add可选`type_kind:"function_block"`是调用者明确选择原生256声明种类；点限定库FB用此字段区分于结构，省略时保持既有解析规则。它不证明库存在，也不要求工具递归证明业务依赖。已知标量/结构与显式FB种类矛盾仍拒绝。FBI天然FB，不接受type_kind或category；LD引用按直接HCP准确类型身份处理，不解析图形。

两类初值均显式null，生成空原生默认串，不复制/推算布局和地址；VAR原生类型文字大写，FBI保持请求原名称。`instance_type_choices`报告`registered_ld`或`explicit_request`，`library_existence_checked=false`且`compile_pending=true`。工程登记和可读文件哈希仍冻结，外部安装库不宣称已解析或冻结；库存在性、引用和语义交调用AI及AutoShop编译。正文和多文件修改由调用AI显式组织，备份、候选重建、完整回读及非目标保护保持。

该s21样本10条记录与3份整文件exact，正式单项/批量check/build/apply通过且仅目标变化；重开独立分类3个新FBI flags 0→256、其他49源exact，完整读表、组合及恢复0错误编译通过。s21已发布，历史验收仍不能替代调用者本次工程编译。

## FB/FC内部变量

```powershell
python -B $bridge editor-read --project $project --program $program --open --output "$artifacts/variables-before.json"
python -B $bridge editor-variables --project $project --program $program --changes "$artifacts/variables-changes.json" --expect-sha256 $nativeHash --experimental --save
```

`$nativeHash`取该目标最新native_sha256。操作JSON含schema=1与operations，最多32项。以下set的expected取真实原注释；新增名/类型必须依据当前工程，不能跳过依赖检查。

```json
{"schema":1,"operations":[
  {"op":"set","name":"ready","field":"comment","expected":"Original","value":"Updated"},
  {"op":"add","name":"iExampleInput","category":"IN","data_type":"INT","initial_value":"0","comment":"Input"}
]}
```

- FB：已有注释及支持标量初值set；BOOL/INT/DINT及s23 REAL/STRING直接声明保持原行为。VAR/IN/OUT标量初值为字符串，INOUT标量必须null；IN/OUT/INOUT可新增项目结构，内部VAR可新增项目结构或项目FB实例，复杂类型initial_value必须显式null，交给IDE默认初始化。含REAL/STRING成员的扁平结构及注释profile见本页首节。宿主须为已支持LiteST FB，不能用此入口直接修改LD宿主。
- s20方法二可引用准确登记的LiteST/已识别LD项目FB，以及真实类型选择器中的点限定库类型，例如`TRIG.R_TRIG`。冻结准确根定义身份及可读定义文件哈希，不递归证明成员、引用或业务类型使用正确。真实选择器须准确唯一命中；方法二未登记单段库名及未知原生布局仍未实现。方法一库/LD的s21用法见上节，不向editor-variables清单加入type_kind。
- 内部VAR选择器未读取类型分类，未登记点限定名称先标`ide_resolved`，不预断为FB。保存后只接受原生64（结构）或256（FB），核对实际名称/类型文本、VAR类别和已知默认字段；结果`named_type_resolution`与备份`native_added_variables.json`记录实际类型及初值。未保存状态仍待原生回读，不能据此报告已确认FB类型。
- 空表或仅有复杂声明的非空表，可在备份后创建并核对准确默认行，再延后类型选择器预检；有可用标量行时先预检。dry-run不创建行。失败可能留下已知未保存行，先回读现场，不盲目重放。
- FC：独立六列表，没有初值/保持列；已有注释set，VAR/IN/OUT/INOUT标量新增initial_value必须null，s23 REAL/STRING见直接声明一节。s11支持空表首项：备份后核对默认VAR/BOOL六列行，再预检类型/类别选择器。失败可能留已知未保存首行，停止、回读，不保存或重放。dry-run不创建行，selector_preflight=pending_first_default_row表示仍待真实预检。数组/结构等复杂类型、返回类型、FCI和新建FC仍未实现。不要把FB示例字符串初值套给FC。
- 文件export的variables.json只读；FB/FC离线编辑改走offline系列，FC支持标量add或独立delete，不混用add/delete。s22另支持下节限定source_file正文路径，保留完整旧行表，不制造新LF表。不能修改只读快照充当写入接口。整表、正文、原记录和引用类型哈希保护保持，保存前备份，保存后原生/窗口核对。新增INOUT后的调用实参由AI按需求修改，工具不自动绑定。

库/LD引用沿用上面的editor-variables命令及同一JSON格式。以下`ExampleLadderFB`为合成占位，必须替换为本次工程已登记LD功能块的准确名称；`TRIG.R_TRIG`也须在本机真实选择器中存在，不硬编码软件库清单。

```json
{"schema":1,"operations":[
  {"op":"add","name":"fbRise","category":"VAR","data_type":"TRIG.R_TRIG","initial_value":null,"comment":"Rising edge"},
  {"op":"add","name":"fbLadder","category":"VAR","data_type":"ExampleLadderFB","initial_value":null,"comment":"Registered LD type"}
]}
```

上述新增不自动更新正文或绑定参数，调用AI显式组织正文，再交编译。s20已完成限定组合重开、完整回读及组合/恢复0错误编译，保存状态与编译结果仍分别报告。

## FC文件正文（s22限定profile）

使用原offline-export/check/build/apply/restore及`{"schema":1,"targets":[{"file":"CalcDemo.FC","source_file":"CalcDemo-candidate.st"}]}`，正文文件相对changes.json解析，为UTF-8无BOM。可仅修改正文，不需要把变量声明塞进正文或编辑只读快照。

输入须是已识别完整FC，正文行数与行表记录数匹配，三个行字段均属全零profile。仅改正文长度和正文数据，完整保留旧行表、声明及其他边界；不按新LF数生成/补零/删减行记录。已验2→4行输出正文4/行表2，独立匹配4行输入删至1行输出1/4；两份候选与正常IDE整文件exact。

输出可滞后，不能称行表已刷新或直接续用旧工作目录。正常IDE处理后重新读取/export，只有真实取得匹配基线才继续文件路径；不保证一次保存会归一化行表。输入原本滞后、compact/未知布局或非零行字段拒绝，`offline_unsupported_fc_row_metadata`含line、row_index、field、value、byte_offset、profile及reason（计数不匹配含expected）。不要清零或压成单行绕过；旧文件build/apply限制保持。

上述s22路径已在同一既有empty02副本完成正式FC声明、FC文件候选及FBI追加、完整回读，组合和恢复均0错误并发布；它不是s23新增类型的验收结论。HCP被IDE锁住而需窗口声明编辑时，另按[项目登记基线](project-registration.md)显式绑定；offline文件写入仍先关闭工程并使用自己的直接HCP基线。

## 结构/GVT双模式

### 空 GVT 新增首个结构变量

先核对 GVT 当前为零条、结构体已登记且有成员。下例的结构可以含一维数组成员。`initial_value:null` 保留 AutoShop 默认初值。文件直改将同一条操作放入目标表的 `variable_operations`，执行 [关闭工程的预检、构建和应用](offline-editing.md#含数组成员的结构变量)。

```json
{"schema":1,"operations":[{"op":"add","name":"gFirstStructure","data_type":"ST_GvtFirstProbe","comment":"首项结构验收","initial_value":null}]}
```

编辑器先捕获本次闭态工程登记，在同一 PID 打开工程和确切表标签。将上述操作保存到 `table-export` 生成的 `changes.json`。目标窗口应可见，且变量表可正常交互。

```powershell
python -B $bridge table-export "$nativeGvt" --workspace "$work"
python -B $bridge table-editor-edit "$work" --project "$project" --table "$table" --pid $pidValue --project-registration-baseline "$registration" --dry-run
python -B $bridge table-editor-edit "$work" --project "$project" --table "$table" --pid $pidValue --project-registration-baseline "$registration" --experimental --save --backup-root "$backups"
```

空表预检可能回显 `pending_first_default_row`。应用时先保护原表，写入默认 BOOL 行，再从实际选择器核对并设置结构类型。若应用停止，先检查缓冲和磁盘是否已留首行。保存并重开后，用 `table-editor-read` 核对一条声明和默认初值，再通过编译地址清单确认实际分配。

### 新建命名全局变量表

用于 AutoShop V4.12.0.3，在工程原有「全局变量」分类根下建立一张空表。`--name` 填完整表名，不带 `.gvt`。先核对准确的工程路径。下例的 `$stage` 是工程外已有的目录，`$hcp` 指向准确 HCP。

关闭工程后预检，再按计划摘要应用。回执给出新表、直接 HCP 登记和 `folder.txt` 的成对校验，以及唯一备份路径。

```powershell
python -B $bridge offline-gvt-plan --project $hcp --name BridgeNamedGlobals --output "$stage/named-gvt-file.json"
$hash = (Get-FileHash "$stage/named-gvt-file.json" -Algorithm SHA256).Hash.ToLower()
python -B $bridge offline-gvt-create --plan-file "$stage/named-gvt-file.json" --expect-plan-sha256 $hash --backup-root "$stage/gvt-backups" --experimental
```

编辑器使用指定 PID 和本次关闭工程时取得的登记基线。保持目标工程无未保存内容及活动编辑单元格。AutoShop 先创建编号空表，随后将其改为请求的名称。流程会激活目标窗口以打开树中的原生菜单。

```powershell
python -B $bridge project-registration-capture --project $hcp --pid $pidValue --output "$stage/registration.json"
# 在同一 AutoShop 进程打开目标工程后继续
python -B $bridge object-plan --project $hcp --pid $pidValue --kind gvt --name BridgeNamedGlobals --project-registration-baseline "$stage/registration.json" --save-project --output "$stage/named-gvt-editor.json"
python -B $bridge object-create --plan-file "$stage/named-gvt-editor.json" --backup-root "$stage/gvt-backups" --experimental
```

如返回 `object_created_pending_registration`，在工程正常关闭后核对新 HCP 登记，并重新捕获编辑器登记基线。部分失败时根据备份中的阶段记录核对是否已留下编号表或命名表，再决定后续步骤。创建完成后用 `project-summary` 查看登记，用 `declarations-read` 读取确切的 `.gvt` 文件。新增首条变量可用已有 `offline-*` 变量操作，或用 `table-export`、`table-editor-edit --save` 修改准确的命名表。重开编译后重新读取实际地址。

### 指定位置插入或移动 GVT 声明

闭态文件流程支持按当前 GVT 的准确变量名设置 `before` 或 `after`。用 `add` 插入新声明，用 `move` 移动已有声明。预检回显原始和最终序号，应用保留已有声明的完整原生记录，随后重开核对顺序及编译。[请求示例](offline-editing.md#gvt-指定位置插入和换序)

AutoShop V4.12.0.3 打开时，`table-editor-edit` 的 GVT `add` 也接受 `before` 或 `after`，主 GVT 和命名 GVT 均已验。锚点按当前表的准确声明名解析，同批操作依次执行。将以下请求写入 `table-export` 工作区中的 `changes.json`。

```json
{"schema":1,"operations":[
  {"op":"add","name":"iStationMode","data_type":"INT","initial_value":"0","comment":"工位模式","before":"iStationStep"}
]}
```

先打开并激活已核对登记的变量表，再走 `table-editor-edit --dry-run`。检查 `gvt_order_changes` 的最终序号。应用须明确传 `--experimental` 和备份目录。需要直接持久化时在本次应用传 `--save`。保留未保存草稿时使用 `table-editor-diff` 查看新增位置，然后在 AutoShop 显式保存。AutoShop 可能刷新同名 `.csv` 监视文件，`gvt_companion` 返回备份和前后哈希。失败时按 `phase`、`disk_state` 和 `backup` 核对现场。保存后刷新登记基线，再重开回读并编译。

应用时可传 `--open --save` 打开目标标签并显式保存。位置插入遇到未物化的 GVT ID 或位长时，Bridge 会先滚动并读回实际表格，核对已有字段后才开始写入。若有这一阶段，查看备份中的 `table_editor_preparation.json`。

编辑器中的 `move` 使用同一 `table-editor-edit` 入口。按表的准确变量名相对移动。移动清单单独执行，锚点按每一步的当前顺序解析。V4.12.0.3 Easy522 还支持 D 区绑定的 `INT`／`DINT`／`REAL` 及 M 区绑定的 `BOOL`。回执 `gvt_preserved_device_bindings` 列出保留的软元件首址、末址、位长和保持属性。

打开的 GVT 可以保持数组和结构的监视分支展开。标量换序按声明根名和逻辑序位预检，保存时核对原生声明和各监视块。展开的子项没有独立的声明序位。

同一入口也可移动私有、默认空初值的一维 `INT[n]` 数组和已登记的结构体根。未绑定复杂根覆盖不保持的声明。Easy522 上的一维 `INT` 数组和扁平全 `INT` 结构可以保留已核对的 D 区绑定。结构根覆盖保持区和不保持区。12 个 `INT` 成员的根绑定 `D1670` 时，`gvt_preserved_device_bindings` 回显 `D1670`～`D1681`、192 位及 `retention: true`。每次移动一个复杂根。预检核对原生初值和当前监视条目，应用通过 AutoShop 类型控件保留空原生初值。此路径无需剪贴板，回执的 `route` 为 `native_default_fields`。

将一维 INT 数组移到表尾的展开结构之后时，回读会核对实际声明根、成员全名称及原始物理行。成员行上行号偏移一位的声明副本，只有全部声明字段与前面的实际根一致才可识别。使用 `after` 指定最后一个声明根，保存后仍核对原生 GVT 和同名监视 CSV。

```json
{"schema":1,"operations":[{"op":"move","name":"iStationStep","after":"iStationMode"}]}
```

```json
{"schema":1,"operations":[{"op":"move","name":"arStationSamples","before":"gStationState"}]}
```

```json
{"schema":1,"operations":[{"op":"move","name":"gCncYTx","before":"gCncYRx"}]}
```

先检查 `--dry-run` 的 `gvt_order_changes` 和 `native_allocation_updates`。若目标行的显示 ID 或位长还未加载，预检会先滚动并读回实际字段，阶段信息见 `gvt_move_viewport_preparation`。被移动行会获得新的界面 ID，已有编译分配地址会清除，下一次 F7 由 AutoShop 重新分配。标量的剪切与粘贴需要 Bridge 能完整保护的剪贴板格式。直接持久化用 `--experimental --save`，核对实际原生字节及同名 CSV 监视块。未传 `--save` 时先用 `table-editor-diff` 审查草稿。若回执为 `gvt_editor_move_partial`，检查阶段、备份、草稿和磁盘状态，再决定后续操作。

### 对照变量表草稿和磁盘

`table-editor-diff` 比较活动 GVT、结构体成员表、LiteST FB／FC、LD FB 或全局 FBI 与已保存的原生声明。先在关闭工程时捕获登记基线，再打开同一工程及目标表。提交当前单元格后即可读取未保存草稿。

```powershell
python -B $bridge table-editor-diff --project $hcp --table 变量表 --pid $pidValue --registration-baseline "$stage/registration.json" --limit 20 --output "$stage/table-diff.json"
python -B $bridge table-editor-diff --project $hcp --table FC_BridgeAdd.FC --pid $pidValue --registration-baseline "$stage/registration.json"
python -B $bridge table-editor-diff --project $hcp --table BridgeBlankLdFb.FB --pid $pidValue --registration-baseline "$stage/registration.json"
python -B $bridge table-editor-diff --project $hcp --table 功能块实例.fbi --pid $pidValue --registration-baseline "$stage/registration.json"
```

全局 FBI 表激活时，可重复指定 `--fbi-initial-instance` 查看最多 32 个已有同型实例的初值差异。比对实例显式值和已登记 FB 定义的默认值。工具箱可能展开并改变选区，`selection_restored=false`。检查 `fbi_initializer_coverage`、`changes[].fields.initial_raw.members` 和 `uncompared`。未选实例的初值保持未比较。数组下标、未知默认值或超出可读层级时不推测。

```powershell
python -B $bridge table-editor-diff --project $hcp --table 功能块实例.fbi --pid $pidValue --registration-baseline "$stage/registration.json" --fbi-initial-instance $instanceName --output "$stage/instances-diff.json"
```

回执保留磁盘 `native_sha256`、两次一致读回的草稿摘要、`dirty`、声明数及差异。按确切名称配对。改名显示为旧名移除和新名新增。新增或删除行造成的绝对行号变化不会被计为重新排序。常用字段包括类型、注释、GVT 标量初值、已识别的保持状态和软元件地址。编译分配地址差异单列为 `allocation_observed`。尚无法对照的复杂初值等字段列在 `uncompared`。

GVT 一维、二维 `BOOL`、`INT`、`DINT`、`REAL`、`BYTE` 和 `IP` 数组可比较相同元素类型、相同维数的初值，包括调整行数或列数后的原坐标。`changes[].fields.initial_raw` 提供 `saved`、`editor` 原始初值串和 `elements`。每个元素用从零开始的 `index` 标识，例如 `[2]` 或 `[0, 2]`。元素值为 `null` 表示对应一侧没有显式值，显式 `OFF`、`0` 和 `0.0.0.0` 按原值回报。原生 `n()` 和逗号之间的空槽都按缺省位置处理。读不到初值或布局未知时，初值列为待核对项。元素类型变化或换维时可核对类型变化，前提是编辑器缓存仍可验证。`project-editor-diff` 使用同一规则。

GVT 命名结构数组在元素类型和维数相同的情况下，可比较显式成员值与同维缩放后的移除位置。`changes[].fields.initial_raw.member_runs` 提供零基 `index`、沿最后一维连续的 `count` 和 `members`，每个成员带完整相对 `path`、`saved` 和 `editor`。例如 `[1,1]` 内的 `Child.Samples` 可返回其原生数组值及 `null`，表示从草稿移除。内层基本数组的空槽与等价的 `1()` 按相同默认值处理。对照依赖稳定的注册结构及实际根行初值。未读到初值或无法确认成员布局时，该行初值列在 `uncompared`。

FB 和 FC 比较类别、类型、注释。FB 另比较已识别的同类型标量原生初值。FB 的显示初值、保持和 ID 仅标识为显示字段，FC 原生声明没有独立初值。全局 FBI 比较实例类型、注释、增删和相对顺序，分配地址变化列为观察项。FBI 根行的隐藏初值可能含界面展开的默认值，回执列为待对照项。需要核对实际成员初值时用 `instances-editor-initial-read`。

标签 `dirty` 包含正文或图形状态。正文差异用 `project-editor-diff`，活动 LD 图形差异也可用 `ladder-editor-diff`。LD FB 声明读取要求登记和原生布局同时符合已观察的 6.2 档案。

`--offset` 按差异条目分页，`next_offset` 给出下一页；`--output` 保存全部差异及待核对字段到工程外的新文件。目标须是活动标签，其他草稿、活动单元格、旧登记基线或需要调整视图才能取得的未完整字段会返回原因。对照读取后，缓冲可继续编辑。显式保存后需从关闭的工程重新捕获登记基线。

### 已有 GVT 全局变量原位改名

AutoShop V4.12.0.3 Easy522 已验 INT 标量、BOOL 一维数组、D 区绑定的扁平 INT 结构根，以及带 INT 数组成员的未绑定保持结构根。改名保持声明行、初值、注释、保持属性、软元件映射和已存的原生分配值。操作使用准确旧名，并检查全局声明及已知软元件名称冲突。需要同时改型时，对同一声明分两批预检，分别核对原名和地址。

```json
{"op":"set","field":"name","name":"OldCount","expected":"OldCount","value":"NewCount"}
```

**文件直改。** 关闭整个工程。用 `offline-export`、`offline-check`、`offline-build`、`offline-apply`，将操作放在目标 GVT 的 `variable_operations` 中。要一起更新正文，把实际变更后的全文保存为项目外变更目录中的 `new-body.st`，将精确登记的程序文件和 `source_file` 加入同一 `targets`。核对预检 `gvt_renames` 和 `explicit_source_targets`。

已有可识别的默认空值监视 CSV 时，`gvt_monitor_changes` 回显同一计划中的伴随文件。默认分组放入新名、保留旧名及其他监视项。有值或其他未识别的监视布局沿用原文件。

```json
{
  "schema": 1,
  "targets": [
    {"file":"变量表.gvt","variable_operations":[{"op":"set","field":"name","name":"OldCount","expected":"OldCount","value":"NewCount"}]},
    {"file":"FB_BridgeRenameWitness.FB","source_file":"new-body.st"}
  ]
}
```

**编辑器。** 用 `table-export` 创建 GVT 工作区，将操作写到 `changes.json` 的 `operations`。捕获闭态工程基线，在同一 AutoShop 进程打开 GVT。先用 `--dry-run`，再显式保存。展开分支导致紧凑名称滞后时，`gvt_rename_readback` 记录如何从实际监视根完整回读。回执中的 `editor_generated_files` 可单列 AutoShop 的监视 CSV 刷新，已有监视文件在写前备份。

```powershell
python -B $bridge table-editor-edit "$stage/table" --project $hcp --table 变量表 --pid $pidValue --project-registration-baseline "$stage/registration.json" --dry-run
python -B $bridge table-editor-edit "$stage/table" --project $hcp --table 变量表 --pid $pidValue --project-registration-baseline "$stage/registration.json" --backup-root "$stage/backups" --experimental --save
```

程序正文、LD 引脚和 Modbus 配置里的引用各自处理。已保存 LiteST FB 的调用方在原生改名后仍引用旧名。核对实际引用修改后重开 F7，再读取新名称和编译地址。若报告 `gvt_editor_rename_partial`，先核对 `phase`、原生 SHA-256 和备份，确认缓冲及保存状态后续作。

### 已有结构体根绑定 D 区

此入口用于 AutoShop V4.12.0.3、Easy522 和已登记的现有 GVT 根变量。结构须非空，可包含其他已登记结构，并混合 BOOL、INT、DINT、REAL 标量及其一／二维数组。BOOL 标量连续按位存放，其余成员从新字起始。BOOL 数组、每个嵌套结构和整个结构的占用向上取整到完整字。预检返回成员的首地址、相对 GVT 根的位偏移、占用位长和数组维数。嵌套成员用下一级 `members` 和完整 `full_name` 展开。同批可含不同宽度，完整范围须落在 D0～D7999。名称及顺序取自原生定义。改变根地址会重置编译分配值，保留类型、初值、注释和网络公开属性。[命名结构数组](#已有结构体数组绑定-d-区)

先读取准确变量名和当前根地址，空地址的 `expected` 写 `""`。将下列 JSON 保存为工程目录外的 `bind.json`。

```json
{"changes":[{"name":"gCncPressRx","expected":"","value":"D570"},{"name":"gCncPressTx","expected":"","value":"D610"}]}
```

迁移起址时，`expected` 填现有地址、`value` 填新地址。解除绑定时将 `value` 填为 `""`，回读中的成员 D 地址为空。修改和解除后 AutoShop 在下一次编译重算分配。同一批可把释放的区间分给另一个根，预检按新地址检查重叠。

AutoShop 按 D 区固有属性设置根变量的掉电保持。D0～D999 不保持，D1000～D7999 保持。跨越这条边界的一个结构范围会被原生编辑器拒绝，预检同样阻止应用。将根绑定到属性不同的 D 区时，预检返回 `retention_change_not_allowed`。确认需要此变化时，仅在该条变更上添加 `"allow_retention_change":true`，新计划回显 `retention_change` 的旧值和新值。解除绑定保留现有保持属性。[汇川编程手册 §7.2.2](https://portal-file.inovance.com/owfile/ProdDoc/SC/19012249-SC/A20/19012249-SC_A20_H5U%20and%20Easy%20Series%20Programmable%20Logic%20Controller%20Programming%20Guide_EN_20260616.pdf#page=119)

三工位 Y 轴示例可将 `gCncYRx` 设为 `D650`、`gCncYTx` 设为 `D670`。12 个 `INT` 成员按声明顺序分别占 `D650`～`D661`、`D670`～`D681`。

**文件直改。** 保存并关闭整个工程。`$hcp` 指向准确的 HCP，`$stage` 是工程外已存在的目录。将示例中的 `变量表.gvt` 换成准确的工程登记文件名。

```powershell
python -B $bridge gvt-device-read --project $hcp --table 变量表.gvt --name gCncPressRx --name gCncPressTx
python -B $bridge gvt-device-plan --mode file --project $hcp --table 变量表.gvt --changes "$stage/bind.json" --output "$stage/bind-file.json"
$hash = (Get-FileHash "$stage/bind-file.json" -Algorithm SHA256).Hash.ToLower()
python -B $bridge gvt-device-apply --plan-file "$stage/bind-file.json" --expect-plan-sha256 $hash --backup-root "$stage/backups" --experimental
```

**编辑器。** 在指定 AutoShop 进程仍未打开这个工程时捕获登记。随后打开对应工程和变量表，使工程、标签和单元格都保持干净。`$pidValue` 是这一个进程的 PID。编辑器使用已确认的根行「软元件地址」列，先核对整表缓冲，再显式保存并回读原生 GVT。首次保存可能由 AutoShop 生成默认监视 CSV，回执的 `editor_generated_files` 会单列已核对的文件。

```powershell
python -B $bridge project-registration-capture --project $hcp --pid $pidValue --output "$stage/registration.json"
# 在同一 AutoShop 进程打开准确的 HCP 和变量表后继续
python -B $bridge gvt-device-plan --mode editor --project $hcp --table 变量表.gvt --changes "$stage/bind.json" --output "$stage/bind-editor.json" --pid $pidValue --registration-baseline "$stage/registration.json"
$hash = (Get-FileHash "$stage/bind-editor.json" -Algorithm SHA256).Hash.ToLower()
python -B $bridge gvt-device-apply --plan-file "$stage/bind-editor.json" --expect-plan-sha256 $hash --backup-root "$stage/backups" --experimental --save
```

在预检中核对每个 `old`、`new`、`first`、`last` 和 `members`。例如 `gCncPressRx.Word01` 是 `D570`，`Word12` 是 `D581`，分别偏移 0 和 176 位。`conflicts` 列出和独立 GVT 变量的重叠，此时预检为 `blocked`。`shared_modbus` 列出已识别的共享，包括 FC03 远端 570 到本地 D570、FC16 本地 D610 到远端 610，两行各 12 字。确认它们是设计使用的共享缓冲。`unclassified_modbus_rows` 表示未解析的行，需另核对。此入口不编辑 Modbus 配置。遇到 `partial` 时先核对 `phase`、`disk_state`、`backup` 及实际缓冲，保存状态不明时不要直接重试。

应用后重开工程，执行 F7，再保存关闭并运行 `gvt-device-read`。回读的 `native.uninterpreted_metadata.address_raw` 是磁盘原生值，`members[].expected_allocated_bit_address` 是按成员定义和 D 区布局展开的位地址。与 F7 后 `VarNameAndAddr.csv` 中的根位地址与位长核对。D570 和 D610 对应的根位地址分别为 `0x4023A0`、`0x402620`，各 192 位。编译之前保存的原生值可为 `0xFFFFFFFF`。

从 ST 逐字搬运迁移时，先确认每个结构成员和原 D 寄存器的顺序、写入方向、周期以及保持需求。验证绑定和 Modbus 任务后，在测试副本删除重复的接收区 `成员 := Dxxx` 和发送区 `Dxxx := 成员`。字节序转换、限幅或握手等业务逻辑仍留在 ST。给同一地址保留原计划中的写入者，避免逐字搬运与直接写成员在同一扫描内相互覆盖。GVT 保持列原样保留，需按所选 D 区和 PLC 设置另行验证实际掉电行为。编译分配与仿真／实机行为分别验收。

### 已有结构体数组绑定 D 区

AutoShop V4.12.0.3 Easy522 可用 `gvt-device-read/plan/apply` 设置、换址和解除一／二维命名结构数组的 D 起址。元素布局取自已登记的 STRU，可包含已支持的嵌套结构和基本类型数组。每个结构元素占用完整字，二维 `[行,列]` 按列先递增。预检检查完整物理范围、独立变量的字位冲突及掉电保持边界。

```json
{"changes":[{"name":"StationSettings","expected":"","value":"D800"}]}
```

回读的第一层 `members` 列出如 `StationSettings[1,0]` 的元素，内部 `members` 列出元素字段。所有 `bit_offset` 都相对于同一个 GVT 根。若每个元素占 35 字，`[2,2]` 从 D800 起总占 D800～D939，`[1,0]` 从 D870 起。由非保持区移入保持区时，在该条请求显式指定 `allow_retention_change:true`，核对预检的旧值与新值。解除绑定填写空字符串。编辑器应用显式 `--save` 后回读。若 AutoShop 在同名监视 CSV 的空槽补写结构数组根名，Bridge 会核对原槽顺序和已有监视组。重开 F7 并核对编译位宽。编译后的结构数组成员可用于 [Modbus TCP 映射](capabilities.md#命名结构数组成员映射)。

### 已绑定 D 区的命名结构数组调整

默认初值的一／二维命名结构数组可通过 `set data_type` 保留 D 起址调整尺寸和维数。预检的 `gvt_type_changes.device_range` 给出 `first`、`before_last` 和 `after_last`。重开 F7 后用 `gvt-device-read` 核对实际分配。下例使用原工程已登记的结构。

```json
{"op":"set","name":"StationSettings","field":"data_type","expected":"ST_Station[4]","value":"ST_Station[2,2]"}
```

默认初值时，两种模式均可更换已登记的结构元素类型，新元素采用新结构默认初值。编辑器在同维换型时先保留原类型、元素总数和 D 起址临时换维，再切到最终类型和维数。预检的 `editor_element_transition` 列临时类型，两次选择在同一缓冲中完成。显式 `--save` 只保存核对后的目标状态。AutoShop 在同名监视 CSV 补写默认空槽时，回执列出已核对的更新及原文件备份。若编辑器未保留预检的 D 起址，校验在保存前停止。

带显式初值且保持元素类型及维数时，两种方式都可用 `set data_type`。扩容保留已有坐标，缩容移除超出边界的坐标。例如从 `[2,2]` 缩为 `[2,1]` 时保留 `[0,0]` 和 `[1,0]`。用 `table-export` 创建编辑器工作区，将操作放入 `changes.json` 的 `operations`，先 `table-editor-edit --dry-run`，确认 `gvt_type_changes` 后再显式 `--save`。Bridge 从当前表的完整根行读取初值，逐项核对编辑后的缓冲和保存后的原生初值。保留元素类型但更换维数时，两种方式都明确使用 `row_major`。

AutoShop 可能把已保留元素内部的默认槽从 `1()` 改写为逗号间的空槽。`gvt_initializer_encodings` 记录预检和编辑器的两种写法，只有成员路径和显式值一致时才接受该表示。正式保存后核对磁盘与已确认缓冲的原生初值串。

```json
{"op":"set","name":"StationSettings","field":"data_type","expected":"ST_Station[2,2]","value":"ST_Station[3]","initial_migration":"row_major"}
```

该例将原 `[0,0]`、`[0,1]`、`[1,0]` 对应到新 `[0]`、`[1]`、`[2]`。原 `[1,1]` 超出新容量，预检列入 `removed_runs`。`retained_runs` 列出各段旧下标、新下标和连续元素数。省略 `initial_migration` 时，带初值换维在预检拒绝。

编辑器换维支持恢复结构元素内的已识别标量及一／二维基础数组初值。换维后先核对 AutoShop 清空的根记录，再按外层坐标、成员路径和内层坐标写回非默认值。回执的 `gvt_member_editor_readback` 记录实际目标路径。编辑器生成的等价默认槽可保留，保存后核对实际原生初值及监视 CSV。含旧数组坐标的既有监视分组使用文件模式，同一根的换维和个别成员编辑分开提交。

更换已登记的结构元素类型且保持维数时，使用 `initial_migration:"matching_members"`。该方式按相同完整成员路径和相同原生类型迁移，允许同批调整外层各维尺寸，并保留仍在目标范围内的坐标。举例，从 `ST_StationOld[2,2]` 改为 `ST_StationNew[2,1]` 时，`[0,0]` 和 `[1,0]` 内匹配的成员可保留。预检中的 `member_runs` 给出 `retained_members`、`removed_members` 与 `defaulted_members`，新结构成员顺序与位址按目标定义处理。更新成员类型或删去成员时，原值列入移除，目标新增或变化的成员使用默认值。

闭态 `offline-*` 中，显式 `initial_migration` 同时核对同名 GVT 监视 CSV。换维按行优先重新计算外层坐标，同维换型保留坐标。换型的带值成员必须能按相同路径和类型匹配，内层数组核对完整类型。越界、重名、类型变化和无法归属的目标行会阻断。检查 `gvt_monitor_changes[].reviewed_rows` 及备份。仅当监视内容有变化时联写 CSV。此处不承诺编辑器自动迁移监视值。

同时换元素类型和外层维数时，使用 `initial_migration:"row_major_matching_members"`。外层按同一线性序号迁移，元素内按完整路径及原生类型匹配。`member_runs` 给出原、新坐标、线性偏移和保留、移除、默认的成员。`removed_runs` 给出超出目标容量的显式初值位置。同份计划直接核对目标 D 字范围。两种换型策略在编辑器中均可用，已有内层基础数组初值依据相同的成员路径、元素类型和各维长度迁移。

```json
{"op":"set","name":"StationSettings","field":"data_type","expected":"ST_StationOld[3]","value":"ST_StationNew[3,2]","initial_migration":"row_major_matching_members"}
```

初值预检核对成员名、嵌套定义、注释和内层 BOOL／INT／DINT／REAL 数组的原生值与各维边界。外层调整尺寸或换维时，保留所迁移元素中内层数组的原生初值。换元素类型时，内层数组要保持元素类型及每一维长度，才会保留原初值。例如 `REAL[2,2]` 改为 `REAL[2,3]` 时，旧值列入移除，目标成员采用默认值。

### 修改 D 区结构数组的单个成员初值

AutoShop V4.12.0.3 Easy522 保存并关闭工程后，用 `offline-export/check/build/apply`。把操作放入已登记 GVT 的 `variable_operations`。用 `index` 指定零基下标，`member` 使用相对于该元素的点路径。支持已识别的 BOOL／INT／DINT／REAL 标量成员。

```json
{"op":"set","name":"StationSettings","field":"initial_value","index":[1,0],"member":"Child.Counter","expected":"55","value":null}
```

`expected:null` 指当前原生初值省略该成员，文本指当前原生显式值。`value:null` 清除显式值并使用定义默认值。写入显式值时传文本，BOOL 用 `ON` 或 `OFF`。可同批先调整数组类型或尺寸，再按调整后的坐标编辑。预检和构建回执的 `gvt_structure_initial_changes` 列出按请求顺序核对的坐标、成员、旧值与新值。写后可用 `gvt-device-read` 回读根记录和成员地址，再重开 F7 验证。

编辑器使用 `table-export` 创建工作区，在 `changes.json` 的 `operations` 中填写相同结构。打开准确的工程及 GVT，附上项目登记基线，通过 `table-editor-edit --dry-run` 预检，再传 `--experimental --save`。DINT 成员的 `expected:null` 可对默认值设置显式初值，`value:null` 可清除现有初值。AutoShop 保存被清除的 DINT 时会保留成员名和注释，初值留空。Bridge 核对完整成员名、实际单元格及写后原生记录，收起为本次操作新展开的分支。若 AutoShop 保存时新增监视行，回执中的 `editor_generated_files` 列出已核对的新增路径。

#### 修改成员数组里的一个元素

在同一操作增加 `inner_index`。`index` 选择外层结构元素，`member` 定位到数组成员，`inner_index` 选择内层单元格。两层的下标各自使用零基 `[项]` 或 `[行,列]`。例如在 `StructureMatrix[0,0]` 的 `Child.History[1,1]` 设置初值。

```json
{"op":"set","name":"StructureMatrix","field":"initial_value","index":[0,0],"member":"Child.History","inner_index":[1,1],"expected":null,"value":"-2.125000"}
```

为内层单元格传 `expected:null` 可匹配省略的默认槽或 AutoShop 显示的等价默认值。`value:null` 恢复该元素的默认初值，BOOL 为 `OFF`，数值为零。预检分别回显 `index`、`member` 和 `inner_index`。显式值使用文本，例如 `"21"` 或 `"ON"`。读取整个 GVT 初值和绑定地址时用 `gvt-device-read`。写入会核对该根的其他初值以及整表的其余记录。

编辑器在同一变量的连续标量成员操作或连续内层元素操作之间复用已经展开的分支。每条实际编辑依次核对完整单元格名称和旧值，一组结束时收起本次打开的分支并核对整表缓冲。`gvt_member_editor_readback` 保留实际编辑顺序和每条操作新展开后恢复的分支计数。

### 已有标量和一维数组绑定 D 或 M 区

AutoShop V4.12.0.3 Easy522 可用上节的同一组 `gvt-device-read`、`gvt-device-plan` 和 `gvt-device-apply` 设置、换址和解除。`INT` 占一个 D 字，`DINT` 和 `REAL` 各占两个 D 字，`BOOL` 占一位 M。一维数组按元素数连续展开。`last` 是整项占用末址，`members` 按零基下标列出数组元素起址。用准确的变量名和旧地址，编辑器仍须显式 `--save`。

```json
{"changes":[{"name":"FloatsD","expected":"","value":"D650"},{"name":"BitsM","expected":"","value":"M610"}]}
```

若 `FloatsD` 为 `REAL[4]`，占用 D650～D657，末元素从 D656 开始。若 `BitsM` 为 `BOOL[8]`，占用 M610～M617。独立 GVT 变量在同一区的重叠会阻止应用，已识别的 Modbus 行共享在 `shared_modbus` 中单列。D0～D999 和 M0～M999 为不保持区，D1000～D7999 和 M1000～M7999 为保持区。跨区预检返回 `mixed_d_retention_area` 或 `mixed_m_retention_area`。例如从 M610 移到 M1000，需要在这一条请求中确认 `allow_retention_change:true`。解除后保留该变量当前的保持属性。

重开执行 F7，再关闭回读 `native.uninterpreted_metadata.address_raw` 和 `VarNameAndAddr.csv`。STRING 及其他软元件区需要单独验证。

### 已有二维数值数组绑定 D 区

使用同一组 `gvt-device-read/plan/apply`，支持 V4.12.0.3 Easy522 的 `INT[n,m]`、`DINT[n,m]` 和 `REAL[n,m]`。按零基 `[行,列]` 展开，第二维先递增。独立声明即使只占用数组最后一个字也会阻止应用。编辑器模式须显式保存。

```json
{"changes":[{"name":"RetentionRealMatrix","expected":"","value":"D2850"}]}
```

例如 `REAL[2,3]` 在 D2850～D2861 占 192 位，`[0,1]` 从 D2852 开始，`[1,0]` 从 D2856 开始，`[1,2]` 从 D2860 开始。预检及回读中的元素位址是由原生维数和根地址计算的，F7 后按 `VarNameAndAddr.csv` 核对根地址及总位宽。换址使用精确的旧地址，解除时传空字符串，跨保持分界的完整区间由预检拒绝。

### 已有二维 BOOL 数组绑定 M 区

V4.12.0.3 Easy522 的 `BOOL[n,m]` 可通过同一组 `gvt-device-read/plan/apply` 绑定 M 区。每个元素占一位，并按零基 `[行,列]` 顺序递增列下标。例中 `BOOL[2,3]` 覆盖 M740～M745，`[0,2]` 对应 M742，`[1,0]` 对应 M743。

```json
{"changes":[{"name":"MatrixBoolProbe","expected":"","value":"M740"}]}
```

由不保持区移到 M1260 时，在该条请求中传 `allow_retention_change:true` 并核对预检中的新保持值。跨 M999／M1000 的区间被拒绝，解除绑定保留当前保持属性。读回时将预览的 `members` 地址与数组维数核对，再用本次 F7 的地址清单核对根分配及总位宽。

编辑器保存时，若 AutoShop 在同名监视 CSV 中为新增变量补上默认行，Bridge 核对已有组、历史名称、空监视槽和组顺序，并在回执中记录这次伴随变化。

### 已有标量 BOOL 绑定 D 字内单个位

V4.12.0.3 Easy522 的标量 `BOOL` 可用同一组读、预检、应用命令绑定 `D650.3` 这类 `D字.位`。字范围为 0～7999，位范围为 0～15。按当前回读填写 `expected`。例如把 `D650.3` 换到 `D1000.15` 时显式接受保持属性变化。

```json
{"changes":[{"name":"BridgeBitProbe","expected":"D650.3","value":"D1000.15","allow_retention_change":true}]}
```

同字的不同位可分别绑定。若目标位落在其他 GVT 变量占用的整字或位区内，预检返回冲突；同址的 Modbus 映射仍作为共享单列。`value` 为空字符串时解除并保留当前保持状态。`first` 与 `last` 都是完整的 D 字位，`bit_length` 为 1。F7 后，用 `VarNameAndAddr.csv` 和原生 `address_raw` 核对位址。实测覆盖标量自身的绑定、换址和解除。

### 已有标量 BOOL 绑定 X 或 Y 单点

V4.12.0.3 Easy522 的 `gvt-device-read/plan/apply` 支持标量 BOOL 绑定 X 输入位和 Y 输出位。地址使用规范八进制形式，范围为 X0～X1777 和 Y0～Y1777。例如 `X10` 表示从 X0 起算的第 8 位。[汇川编程手册 §7.2.1](https://portal-file.inovance.com/owfile/ProdDoc/SC/19012249-SC/A20/19012249-SC_A20_H5U%20and%20Easy%20Series%20Programmable%20Logic%20Controller%20Programming%20Guide_EN_20260616.pdf#page=118)

```json
{"changes":[{"name":"BridgeIoBit","expected":"M1000","value":"X1777","allow_retention_change":true}]}
```

填写准确的旧地址和目标地址，继续使用上面的文件或编辑器调用。X、Y 绑定为不保持，从保持区迁入需在对应项显式接受变化。解除绑定时 `value` 填空字符串。预检按 X、Y 各自的单点占用核对其他声明。编辑器重开后若显示与原生绑定精确匹配的地址预览，`allocation_previews` 记录界面值和磁盘待分配值。重开做 F7 后，用 `gvt-device-read` 的原生位址与本轮 `VarNameAndAddr.csv` 对照。此项验收范围为工程保存和离线编译。

### 已有全局变量的掉电保持

在指定的已保存 GVT 文件按精确变量名读取。可重复传入 `--name`，一次最多 32 个。返回 `retention:true/false`、原生标志和记录摘要。未知原生标志返回 `status:unsupported_flags` 和 `retention:null`。

```powershell
python -B $bridge gvt-retention-read "$project/Globals.gvt" --name RecipeList --name StationConfig
```

关闭工程后使用 [offline 系列](offline-editing.md)的导出、预检、构建和应用。把下例作为目标 GVT 的一项 `variable_operations`。两个属性值使用 JSON 布尔值。从新读取结果取得 `expected`。

```json
{
  "op": "set",
  "name": "RecipeList",
  "field": "retention",
  "expected": false,
  "value": true
}
```

写入仅变更目标记录内已确认的 0x101／0x102 标志。原生变量名、类型、地址、初值、注释和其余文件保持。未知标志、已有软元件映射或未知尾字段会停止。AutoShop V4.12.0.3 重开时会按保持区重算界面上的分配地址。例如从保持切到不保持时，界面可能由 `0x2000000` 变为 `0x2100790`。调用方涉及地址绑定时，需把打开或编译后重分配单独核对。

### s30普通根引用请求示例

以下名称为自造示例，`RegisteredRecord`须替换为调用工程准确登记且非空的结构根名。只编辑独立changes清单，不修改只读快照或原生文件。

STRU成员清单（无初值字段）：

```json
{"schema":1,"operations":[{"op":"add","name":"nestedItem","data_type":"RegisteredRecord","comment":""}]}
```

GVT结构根声明清单：

```json
{"schema":1,"operations":[{"op":"add","name":"recordItem","data_type":"RegisteredRecord","initial_value":null,"comment":""}]}
```

文件模式的命名结构新增使用闭工程`offline-export/check/build/apply`工程上下文；将相应操作放入准确目标的`variable_operations`，按[离线开发](offline-editing.md)的targets格式组织。独立旧`table-check/build/apply`没有取得新增工程类型目录资格。编辑器模式沿`table-editor-edit`，绑定当前准确工程／表／PID及冻结基线，显式保存后完整核对。不要在文件修改后保存旧窗口；保存后先刷新登记凭据再开始另一轮保存。

文件模式保持已有同名CSV全部原字节。非空表正常IDE保存的已验伴随变化限定为完整旧prefix保持、缺失root按名称追加四个空槽；本批空表0→2保存另有独立reset profile：保留同UTF16LE BOM及三行header，原16组20行四槽均为空，输出仅当前两根四空槽（1222→290字节），并核原native空表及新native整文件候选exact。槽位语义、reset原因及显示id含义未推断，不增加通用reset权限，不称永久无关缓存，不由工具补造CSV或放宽未知差量。任何未知伴随变化停止并保留实际保存、原始错误及备份，不能重发新增凑通过。

```powershell
python -B $bridge table-export $tableNative --workspace $tableWork
python -B $bridge table-check $tableWork
```

只编辑新工作目录changes.json，table.json/original.native/manifest只读。set示例：

```json
{"schema":1,"operations":[
  {"op":"set","name":"ready","field":"comment","expected":"Original","value":"Updated"}
]}
```

结构成员add只有op/name/data_type/comment；GVT新增标量还需initial_value字符串。BOOL/INT/DINT保持原规则，BOOL用ON/OFF，INT/DINT用规范十进制；s23 REAL/STRING见直接声明一节。结构定义没有初值/保持/地址。方法二的空/非空GVT支持准确登记的非空结构根；本候选增加含ARRAY／嵌套成员根的普通引用，初值必须null，不递归生成成员值。s24扁平REAL/STRING历史范围与s30限定原生验收／待验软件包状态分别见首节；方法一结构引用新增走offline系列，旧table-check/build/apply不新增结构类型变量。已有结构成员名称走正规改名；类型/保持/地址和删除不在此普通add/set接口中。

s20平面BOOL/INT/DINT结构可混合空/非空成员注释，两模式及[正规改名](structure-renaming.md)使用同一已观察默认模板。FB仅输出有注释成员的`name:=\x07comment`，是否追加`, `依据该成员在原定义中是否末项；末项无注释时可能保留尾随`, `，不能过滤后join、trim或删注释。全空注释仍为空初始化串；GVT使用其独立空串布局，不套FB语法。初值仍显式null；`=`/`#`原样保留，`(),:`等未观察注释语法、嵌套/数组及值初始化构造仍待。混合注释已完成正常保存、方法一完整候选对照、重开完整回读及组合/恢复0错误编译。

文件路径：`table-build WORK --output NEW_CANDIDATE --experimental`生成独立候选；`table-apply WORK --experimental`备份后覆盖。用户需安排重开工程加载，再编译。

编辑器路径：

```powershell
python -B $bridge table-editor-read --project $project --table $tableName --open --output "$artifacts/table-before.json"
python -B $bridge table-editor-edit $tableWork --project $project --table $tableName --dry-run
python -B $bridge table-editor-edit $tableWork --project $project --table $tableName --open --experimental --save --close
```

不用先table-apply；`$tableName`是工程中准确表名。GVT新增要求重新导出并绑定同目录全部GVT基线/集合及跨表重名，不能复制旧地址或用target重定向。地址由IDE保存/编译分配。窗口读取是声明作用域，不包含所有展开监视成员；ID/长度空值表示本次未取得，不补0、不从磁盘伪装窗口回读。

## 全局FB实例

V4.12.0.3 已验对项目内已登记 FB 新增内部 `VAR` 和全局 FBI 实例，包含空 FBI 首项。使用 IDE 默认初值并保存、重开及编译。工程锁住 HCP 时，两组 CLI 可各自使用当前的[工程登记基线](project-registration.md)。有一组已保存后，需重新捕获基线再提交另一组。

```powershell
python -B $bridge instances-editor-read --project $project --table $instanceTable --open --output "$artifacts/instances-before.json"
python -B $bridge instances-editor-add --project $project --table $instanceTable --changes "$artifacts/instances-changes.json" --expect-sha256 $fbiHash --dry-run
python -B $bridge instances-editor-add --project $project --table $instanceTable --changes "$artifacts/instances-changes.json" --expect-sha256 $fbiHash --experimental --save
```

FBI哈希取当次读取；清单schema=1/operations，initial_value必须null，不带category。支持已观察非空11列表或严格空FBI profile。s20方法二支持准确登记的LiteST/已识别LD项目FB和点限定库FB；FBI使用自身FB专用选择器，须准确唯一命中。根定义身份、可读文件哈希、跨GVT名称及完整表保护保留，不要求递归证明业务布局。无关GVT未解析时保护其可读文件哈希，不阻断已支持FBI目标。

```json
{"schema":1,"operations":[
  {"op":"add","name":"fbRiseGlobal","data_type":"TRIG.R_TRIG","initial_value":null,"comment":"Rising edge"},
  {"op":"add","name":"fbLadderGlobal","data_type":"ExampleLadderFB","initial_value":null,"comment":"Registered LD type"}
]}
```

`ExampleLadderFB`须替换为本次已登记LD类型；方法二库名也取真实选择器。s18文件模式项目LiteST FB新增见[offline系列](offline-editing.md#全局fbi项目fb实例s18)，方法一库/LD的s21格式见本页上节。方法二未登记单段库名、任意容器构造仍待。删除改走独立声明入口，已识别FBI原件可backup/restore；严格profile可两模式删空。空表dry-run返回selector_preflight=pending_first_default_row，不创建行/备份；真实执行先备份、核对IDE默认首行，再预检选择器。失败可能留已知未保存行，先回读，不重放。未知HCPP的s22独立项目基线见[登记说明](project-registration.md)，不拿旧正文凭据绕过。

FBI新增逐格操作读取新行完整11列，并核对全部声明名称、计数及唯一ID；保存前和保存后仍完整读取整表，不以局部页冒充完整回读。新增入口允许区分界面分配预览与原生地址，结果分开报告：

- `allocation_preview.before/after_save`列出对应时点UI与原生地址差异；`scope=not_saved_native_allocation`表示尚无获准的旧原生地址写入差量，不代表预览已写入文件。
- 若IDE保存时实际更新旧地址，只有已知地址字段的4字节精确等于写前冻结完整UI地址、且该记录其余字节全部保持，才接受。更新逐项列在`native_allocation_updates`，scope变为`editor_preview_with_native_updates`；这与仍存在的显示预览差异分开处理。
- flags、类型、初值、注释、记录长度或其他旧记录字节变化仍停止；没有上述显式冻结预览的其他入口保持严格原记录检查。不透明容器差量另报，不生成或改写未知字节。

库/LD正常保存、重开完整回读及组合/恢复0错误编译已限定验收；1623项回归通过（1项主机权限跳过）。以后加载/编译改变原生文件须重新读取、导出及获取哈希，不沿用旧工作目录。

## 系统定义及受限新建

系统表只读：`system-variables-read --project PROJECT --definitions-dir USER_INSTALL_XML_DIR --table TABLE --limit 20`；或用`--type-name TYPE`/`--search TEXT`/`--offset N`有界查询。需要用户实际安装XML和工程型号，SVT占位不是空GVT，结果不是PLC在线值，不推算未知地址单位。

新建LiteST需用户已从“程序块”打开正常对话框。`object-dialog --project PROJECT`读dialog_sha256，再`object-create-st --project PROJECT --name ExampleTask --source-file INITIAL_SOURCE --expect-dialog-sha256 HASH --experimental`。初始源码UTF8非空，最多1000行，名称ASCII字母开头、字母数字下划线1..59字符；软件可能自动加SBR_，以actual_name/target为准。创建和首次保存前分别备份，`st_created_saved`或`st_created_pending_registration`不等于编译；后者须处理真实工程保存，不重复创建。完整CLI现场另建尚待验证，不作为首次冒烟默认任务。
## 软元件注释

`device-comments-*` 读取并维护已登记 `VarList.gdt` 中的设备地址注释。工程保存关闭后执行。读取返回全部已保存注释，也可重复指定 `--address`；没有保存条目的地址列在 `missing_addresses`。梯形图网络标题和 GVT 变量注释各有独立入口。

V4.12.0.3 Easy522 的写入覆盖 `D0`～`D7999`、`M0`～`M7999`，以及八进制 `X0`～`X1777`、`Y0`～`Y1777`。按 AutoShop 显示的地址填 `address`，例如 `X10`，写入会保留原地址文本。`expected` 使用读出的原注释，新增时用 `null`。`comment` 设为空字符串可清空。多行输入中的 LF 按 AutoShop 原生 CRLF 保存，每条注释上限 254 个 UTF-8 字节。系统地址注释由 AutoShop 提供。

把下列请求保存为 UTF-8 的 `comments.json`。计划和备份放在工程目录外。

```json
{
  "schema": 1,
  "operations": [
    {"address": "X10", "expected": null, "comment": "CNC 就绪输入"},
    {"address": "M12", "expected": "旧说明", "comment": ""}
  ]
}
```

```powershell
python backend/autoshop_bridge_cli.py device-comments-read --project .\Test\Test.hcp --address X10 --address M12
python backend/autoshop_bridge_cli.py device-comments-plan --project .\Test\Test.hcp --changes comments.json --output comment-plan.json
python backend/autoshop_bridge_cli.py device-comments-apply --plan-file comment-plan.json --expect-plan-sha256 <PLAN_SHA256> --backup-root .\backups --experimental
```

核对 `preview` 的旧值、新值、动作及 `plan_sha256`。应用会复核工程和计划基线，写后返回全部 `items`、`disk_readback_verified`、`non_target_unchanged` 及备份目录。备份中的 `original.native` 是替换前完整的 `VarList.gdt`。`partial` 回执记录失败阶段，先按实际落盘及备份核对。

### 在编辑器中维护软元件注释

适用于 V4.12.0.3 Easy522。先按[工程登记基线](project-registration.md)在闭态采集同进程的登记，再打开工程。`--open` 打开工程内的软元件表标签。命令需要干净的编辑状态，按表中实际显示的设备地址读取和选择注释列。读取工作可重复指定 `--address`；空注释返回 `null`。

```powershell
python backend/autoshop_bridge_cli.py device-comments-editor-read --project .\Test\Test.hcp --pid $AutoShopPid --project-registration-baseline project-baseline.json --address X10 --address D570 --open
python backend/autoshop_bridge_cli.py device-comments-editor-edit --project .\Test\Test.hcp --pid $AutoShopPid --project-registration-baseline project-baseline.json --changes comments.json --expect-sha256 $DeviceTableSha256 --dry-run
python backend/autoshop_bridge_cli.py device-comments-editor-edit --project .\Test\Test.hcp --pid $AutoShopPid --project-registration-baseline project-baseline.json --changes comments.json --expect-sha256 $DeviceTableSha256 --save --experimental --backup-root .\backups
```

`$DeviceTableSha256` 取自编辑器读取回执。显式保存时，先备份完整表，再核对写入的缓冲与尚未变化的磁盘基线，最后派发保存并完整回读 `VarList.gdt`。首次保存可能由 AutoShop 生成默认的 `ElemMemoryMgr.gdtx`，回执在 `generated_files` 单列。成功后可继续用同一登记基线读取当前注释，后续编辑使用新的表哈希。其他要求对全部登记文件执行旧哈希校验的命令继续使用新采集的登记基线。遇到 `partial` 时先核对 `phase`、`save_dispatched`、`observed_sha256` 及备份，再决定是否另起操作。

## 撤回结构体草稿的最后一条追加注释

保持活动 STRU 表为唯一未保存标签，要求已有其他成员的注释差异。目标成员的当前注释必须仍与磁盘一致。预览核对整表 before 和 after，再把 draft_sha256 用作 $draftHash。执行后记录 receipt 和 receipt_sha256，分别作为 $receipt 和 $undoHash。两次写入各自留备份，均不保存工程。

```powershell
python -B $bridge table-draft-comment --project $project --table $table --pid $pidValue --registration-baseline $registration --member $member --expected $oldComment --value $newComment
python -B $bridge table-draft-comment --project $project --table $table --pid $pidValue --registration-baseline $registration --member $member --expected $oldComment --value $newComment --experimental --backup-root $backups --expect-draft-sha256 $draftHash
python -B $bridge table-draft-undo --project $project --table $table --pid $pidValue --registration-baseline $registration --receipt $receipt --expect-undo-sha256 $undoHash --experimental --backup-root $backups
```

仅限同一会话、原登记文件和相同表格窗口。保留登记旁的 .table-draft-* 历史目录及备份。只能撤回最后一笔已核实的追加，不支持连续回退。已消费回执、工程哈希变化和草稿变化均须停止。发生不确定派发时先检查现状，不重放旧命令。无法识别编辑器外部修改后又恢复完全相同内容的历史。
