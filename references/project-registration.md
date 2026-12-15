# 显式项目登记基线

s22开发限定验收已通过，第三项追加、恢复及原生最终审计均通过；本页随s22完整包提供，完整交付另做校验。仅在实际安装已支持下列命令后使用；不要修改包清单或旧凭据取得此能力。

## 何时使用

工程打开时HCP可能被IDE独占；未知HCPP头尾只能有界读取，不能证明镜像登记实时。普通无参数路径继续严格处理，不接受未知字段取得写资格。需要在这种工程中扫描、编辑声明或正常新建对象时，显式捕获关闭后的直接HCP项目基线，重开后由工具核对同一进程/工程、完整已映射对象树和全部冻结文件。

该基线是独立协议，不扩大旧`registration-capture`/`--registration-receipt`的已有目标正文范围；两种凭据不能混用。基线、输出及备份放在工程和Skill安装目录之外，使用新的绝对路径。

AutoShop V4.12.0.3 将长工程路径缩略为 `...` 时，继续传入准确的 HCP 完整路径与本次 PID。Bridge 核对可见路径片段、目录中唯一的 HCP、Windows 报告的唯一持有进程及该进程的启动时间。无法确认时停止定位。`project-session-read` 可先检查实际绑定，登记基线仍按下文捕获。

## 对照两份已保存工程

`project-diff` 读取两个独立、已关闭的工程。传入各自的 HCP 或含唯一 HCP 的目录。命令在同一次对照期间独占读取两份 HCP，并在输出前再次核对两份工程的完整文件哈希。

```powershell
python -B $bridge project-diff --left $baselineHcp --right $candidateHcp --output "$artifacts/project-diff.json" --markdown "$artifacts/project-diff.md"
python -B $bridge project-diff --left $baselineHcp --right $candidateHcp --offset 30 --limit 30
```

按工程相对路径配对，报告工程登记、可读取的 ST 正文和声明、LD 网络图元与连接、内嵌 ST 以及登记文件缺失。软元件注释按原生地址报告变更前后文本。Modbus TCP 按唯一端点比较连接参数、原生映射字段和顺序，未配对端点分别列出。若需要指定连接对应关系或解析 GVT 符号绑定，用 `modbus-tcp-diff`。未知布局保留实际哈希和诊断。JSON 包含完整报告，Markdown 提供摘要，两种输出都须位于工程目录之外且使用新路径。同一已打开工程的草稿可用下节入口。

## 对照同一工程的多个草稿

捕获关闭时的工程登记，在原进程重开工程并准备草稿。`project-editor-diff` 自动读取本会话中所有已登记的未保存标签。可以同批检查 ST 正文、LiteST FB／FC 正文和声明、GVT、结构体成员、FBI，以及已支持的 LD 图和 LD FB 声明。

```powershell
python -B $bridge project-editor-diff --project $hcp --pid $pidValue --registration-baseline "$artifacts/registration.json" --output "$artifacts/draft-diff.json"
python -B $bridge project-editor-diff --project $hcp --pid $pidValue --registration-baseline "$artifacts/registration.json" --offset 20
```

命令会切换已打开的标签，两次按相同顺序读取并核对报告一致、文件哈希以及原活动标签。终端按标签分页，`--output` 保存完整差异。分次读取时用 `draft_sha256` 和 `native_sha256` 核对是否为同一状态。工程树或标签变化、其他进程、活动单元格和模态对话框都会导致停止。读取普通 LD 图会核实剪贴板恢复，可能改变图形选区。含内嵌 ST 时只读已经展开的正文控件，整图及控件到网络的绑定列为未覆盖。[内嵌正文对照](ladder-reading.md#对照编辑器草稿和磁盘) 剪贴板格式无法安全恢复时保留图形缺失原因。两次一致的顺序读取仍可能受到操作者在读取间隔内的编辑影响。

### 核对已知的外部磁盘改动

默认遇到登记基线之后的磁盘改动就停止。已确认哪个文件被改时，可对照它当前的磁盘版本和仍打开的编辑器标签。计算该文件实际的新 SHA-256，在 `--disk-change` 写准确的工程内登记相对路径和哈希。子目录使用 `/`。读取多个已确认的改动时重复该参数。

```powershell
python -B $bridge project-editor-diff --project $hcp --pid $pidValue --registration-baseline "$artifacts/registration.json" --disk-change "SBR_BridgeFcDispatch.ST=$newSha256" --output "$artifacts/disk-editor-diff.json"
```

报告分别给出 `closed_native_sha256`、`native_sha256`、`disk_changed_since_capture` 和 `dirty`。已打开且未修改的目标标签也会参加。具名目标的 SHA-256 及其他受保护文件仍须完全匹配。此入口只读取并恢复活动标签，回执用于审查差异。工程修改、同步和保存仍使用各自的资格与保护流程。

## 授权关开工程

先告诉用户准确 HCP、本次任务、要执行的关开动作和有效期。只有用户明确同意后，才为本次任务在工程与 Skill 之外记录授权。安装工具或普通编辑请求不足以授权关开。拒绝、尚未回复或撤回时停止后续动作。同一授权可用于该工程的多次关开，范围变化后取得新许可。文件只记录调用者已取得的许可，CLI 无法从文件识别用户身份。

用 `project-session-read` 读取真实 `session.identity.pid`、`session.identity.creation_time` 和 `session.snapshot_sha256`。保存类似下列的 UTF-8 JSON 到新的 `$scopeFile`。示例中的路径、进程身份、任务和时间都须替换为本次值。只授权关闭或打开时，`actions` 只填写获准项。`reopen` 需要同时获准 `close` 和 `open`。

```json
{"schema":1,"project_file":"C:\\Samples\\Demo\\Demo.hcp","pid":1234,"process_creation_time":134000000000000000,"actions":["close","open"],"task":"修改并回读 Demo 工程的 FB 正文","expires_at":"2030-01-15T10:30:00+08:00"}
```

对已保存的指定工程，先关工程并等待 `project_closed` 与 `hcp_release_verified:true`。`$artifacts` 为工程与 Skill 之外的目录。每次操作的 `--output` 都使用新目录，保留分阶段回执和唯一备份。

```powershell
$state = python -B $bridge project-session-read --project $project --pid $pidValue | ConvertFrom-Json
$scopeHash = (Get-FileHash -LiteralPath $scopeFile -Algorithm SHA256).Hash.ToLowerInvariant()
python -B $bridge project-lifecycle close --project $project --pid $pidValue --expect-snapshot-sha256 $state.session.snapshot_sha256 --authorization-file $scopeFile --expect-authorization-sha256 $scopeHash --output "$artifacts/close-01" --timeout 45
```

闭态修改继续用相应[文件直改](offline-editing.md)的预检、备份、写入和回读。成功后捕获新登记并重新读取空白会话，使用原授权摘要在同一进程打开。

```powershell
python -B $bridge project-registration-capture --project $project --pid $pidValue --output "$artifacts/project-edited.json"
$state = python -B $bridge project-session-read --project $project --pid $pidValue | ConvertFrom-Json
python -B $bridge project-lifecycle open --project $project --pid $pidValue --expect-snapshot-sha256 $state.session.snapshot_sha256 --authorization-file $scopeFile --expect-authorization-sha256 $scopeHash --output "$artifacts/open-01" --timeout 45
```

打开后用新登记基线和适合目标的编辑器读取确认加载结果。单纯重载可把动作改为 `reopen`，工程有未保存内容时先由用户决定如何处理。工程关开本身不保存正文或执行编译。打开仅使用已经运行的、指定 PID 的空白窗口。只接受唯一 HCP、已观察的中文打开框和版本布局。

确认文件名后，若 V4.12.0.3 的长标题出现 `...` 且暂时取不到持有进程，Bridge 在原打开时限内继续观察同一窗口。可见路径片段须与目标一致。返回打开完成前须再次验证指定工程的身份和稳定窗口快照。出现该过渡时，调用者等待本次回执即可。

同一命令会在后续派发前重读授权。过期、文件被改变或被撤回时停止。出现 `project_lifecycle_stopped` 或 `project_lifecycle_cleanup_failed`，先读 `phase`、`dispatched`、`final_snapshot` 和输出目录。退出码 `1` 表示未派发，`2` 表示已有动作可能发生，需查看实际工程及弹窗状态。已关闭工程或已打开文件对话框会如实保留。遇未知提示由用户处理。退出码 `0` 对应动作完成，后续正文读取和编译仍需各自的回执。

## 捕获与调用

先按用户意图保存需要保留的内容并**正常关闭整个目标工程**，保留同一AutoShop空白进程；关闭标签不足够。下面的捕获只读取，不自动保存、关闭、重开或编译：

```powershell
python -B $bridge project-registration-capture --project $project --pid $pidValue --output "$artifacts/project-registration.json"
```

必须使用本次确认的PID，不能照抄历史窗口身份。结果应为`project_registration_baseline_captured`；其中`mutation_authorized=false`表示捕获本身不授权工程写入。工具冻结直接HCP原字节、登记行、完整已映射对象身份、所有登记文件的存在/缺失及哈希和额外原生集合，不使用HCPP签发基线。

目标工程在同一进程/启动身份/主窗口正常重开且干净后，给本次命令显式传基线：

```powershell
python -B $bridge scan $project --project-registration-baseline "$artifacts/project-registration.json" --output "$artifacts/scan.json"
python -B $bridge editor-read --project $project --program $program --pid $pidValue --open --project-registration-baseline "$artifacts/project-registration.json" --output "$artifacts/program-before.json"
python -B $bridge editor-variables --project $project --program $program --pid $pidValue --changes "$artifacts/variables-changes.json" --expect-sha256 $nativeHash --project-registration-baseline "$artifacts/project-registration.json" --experimental --save
```

变量清单仍按[变量和表](data-editing.md)组织，哈希取本次真实读取；基线不是替代正文/整表、未保存状态、并发、备份和写后回读的通行证。每次命令进入、注册读取及成功返回前均检查相关状态；只有明确写目标及既有写入器已验证的关联变化可变化。无关文件、树身份或脏文档变化会停止。

`--project-registration-baseline`仅接入以下CLI：

- `scan`、`project-summary`、`code-context`、`editor-read`、`editor-sync`、`editor-variables`。
- `editor-open` 和 `editor-close` 在清洁工程中处理指定程序标签。现成正文草稿使用 `editor-read --draft` 与同凭据的 `editor-save`，允许指定标签处于修改状态。 [草稿实例](source-editing.md)
- `table-editor-read`、`table-editor-edit`。
- `instances-editor-read`、`instances-editor-add`、`instances-editor-edit`、`instances-editor-initial-read`。
- `object-plan`；`object-create`自动绑定已验证plan内的基线，不另加这个参数。

正文工作目录先按[source-editing](source-editing.md)准备和预检，再给`editor-sync`同一项目基线；其原native哈希/正文/保存保护保持，旧正文凭据不混用。不要给旧`build/apply`或`offline-*`添加此参数。已有正文凭据仍沿其独立接口；关闭工程的offline流程直接读取HCP，仍使用自己的完整工作目录基线。

## 正常创建与持久登记待确认

正常创建LiteST FB或结构时，将基线给`object-plan`，其余名称、初始正文/成员和保存选项依实际需求提供：

```powershell
python -B $bridge object-plan --project $project --pid $pidValue --kind litest-fb --name $newName --source-file "$artifacts/initial.st" --output "$artifacts/object-plan.json" --project-registration-baseline "$artifacts/project-registration.json" --save-project
python -B $bridge object-create --plan-file "$artifacts/object-plan.json" --experimental --backup-root "$artifacts/creation-backups"
```

`--save-project`是本次明确保存工程登记的选项，不授权自动关闭工程。创建只允许计划内一个新对象/文件，原有对象及非目标保持；工具核对正常创建对话框及实际新目标，软件生成容器和登记，不手写HCP或猜新对象ID。

来源`kind=closed_hcp_live_tree_verified`及`registration_mapping_scope=captured_objects_only`只说明关闭时捕获的映射已按本次实时树/文件核对。HCP仍被锁住时，`current_hcp_verified=false`；新增对象不能被旧捕获映射冒充为已持久登记。

创建成功保存正文/成员后仍可能返回`object_created_pending_registration`及`requires_project_registration_refresh=true`。若`--save-project`已经执行，结果会说明仍需`close_and_capture_direct_hcp; do_not_repeat_creation_or_save`：按授权正常关闭工程，重新直接捕获HCP，核对旧登记保持和唯一计划新增，再重开使用新基线。不要循环保存或重新创建来消除pending。

## 失效与异常

保存后原生文件、依赖、对象树、工程或进程身份变化都会使旧文件基线失效；下一次修改先正常关闭并重新捕获。可以在一个受支持的清单中组织多项修改以减少重复生命周期操作，但不能篡改凭据哈希续用旧基线。未保存缓冲先按现场处理，不靠关闭丢弃或伪造干净状态。

非0、未知模态或写入结果不确定时停止依赖写入。错误若带`operation_result`和`operation_may_have_completed=true`，表示写入可能已经完成而最终保护停止；先完整核对当前状态及备份，不重放。工具不自动重试关开、保存、编译或恢复，不操作PLC；Skill也不新增这些授权。

## 本轮实际范围

同一既有empty02安全副本未手改未知头尾：正式scan、FC声明编辑、FB初始化及结构完整创建已验证；FB首次异步标签守卫停止后按现场恢复，没有重发创建。关闭直读HCP确认旧46登记行及唯一新增结构。空FBI两项已保存、重开完整回读，2026-10-29 21:03:55组合编译0错误；第三项终态写入已完成，21:11:23组合及21:16:23恢复均0错误；14根原生与起点字节相同并干净关闭。该证据不等于未知HCPP已被完整解析，也不扩大到任意版本、未知容器或自动工程生命周期。

`editor-sync`可用同一项目基线接入既有正文工作流（CLI路由/别名有回归，本批未另重复其真实正文保存验收）；初始空白ST等未识别原生容器仍单独未实现，不以登记资格冒充格式支持。未知HCPP并未解码，最终软件保存/编译可正常改变头尾；工具不清零、改未知字段或要求变零。
