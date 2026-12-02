# 现场简报安全中继

编辑席提交采访现场的简报，复核席决定版本、禁发时刻和接收组。记者站在场次订阅期内领取自己的投递流。中心可以更正、撤回稿件或结束场次。曾经进入队列但已无权发出的正文以原序号的链路承诺占位，便于延迟接收方验证连续性。

## 运行

使用 Python 3.11 或更新版本及 SQLite 标准库。支持 Linux 和 macOS，无第三方包。

```sh
python3 -m pressmesh demo
python3 -m unittest discover -s tests -v
python3 -m compileall -q pressmesh tests
```

演示创建临时的中心和两个记者站账本，依次办理禁发稿、解禁、更正收窄、迟到领取、确认与撤回，再核对中心及两个分站的账本。所有内容均为合成数据。

## 工作流程

- 中心设立由当前系统账户专用的工作目录，权限设为 `0700`。使用 `init hub` 初始化 SQLite，使用 `new-secret` 生成中心账本签章材料。记者站的本机账本用 `init edge` 初始化。
- 中心以 `new-config actor` 或 `new-config desk` 生成各自独立的配置。中心登记人员时提交包含 `actor`、`role`、`material` 的对象，角色为 `editor`、`reviewer` 或 `auditor`。分站登记对象含 `desk`、`label`、`audience`、`material`。可用组别为 `press`、`guests`、`desk`。各个配置通过受控路径发给其持有人。
- 编辑席封签办理请求，中心通过 `hub operate` 处理。办理号与已成功办理的动作和正文绑定。丢失结果时用同一办理号签出新信封。原信封的认证引用只受理一次。
- 分站可通过私有 Unix socket 同步。中心运行 `hub serve`，分站以 `edge sync` 连接同一 socket。分站会先补交已落盘的确认，再领取新批次。分站也可以把领取、投递和确认文件依次交给对方，由 `courier-request`、`courier-dispatch`、`courier-accept`、`courier-confirm` 分别办理。每个交接号对应一个已签领取件。重复运行可找回同一交接状态，重新授权时使用新的交接号。各子命令可用 `--help` 查看参数。
- 分站用 `edge list` 查阅在手简报，用 `edge read` 将选定正文写入指定新文件。只有本机已追到同一签章批次的中心水位，读期才开放。读期最长 300 秒，每条简报还受自身订阅截止约束。部分接收、许可到期或本机时钟偏差过大会暂停查阅。使用 `edge diagnose` 查看暂停原因、下一个有效期和本机仍待报告的回执。
- 中心可按简报和分站查询已确认的具体事件。签收区分实际应用、重叠略过以及只收到承诺。独立导出的确认清单由中心签章，后续水位推进不改变原清单的核查范围。中心和分站各自有 `inspect`，中心另可生成签章 SQLite 检查点供检查。

## 跨场次更正回告

下一场采访跟进同一件事、需要更正上一场已发出的背景稿时，新稿的题目与正文可能仍在禁发期，而旧稿读者未必获准参加新场次。系统在普通投递流上增加第三种条目 `notice`（更正回告），与 `show`/`hide` 共用队列、链路承诺、签章批次和持久确认，不另开通道。

- 编辑席提交新稿时用 `draft` 的关联字段指向要更正的旧稿：`corrects` 为旧稿编号，可选 `corrects_revision` 钉住具体旧发布（缺省取旧稿当前 live 版本）；`notice` 是旧读者获准看到的最小更正说明（不得包含新稿题目/正文），`notice_at` 是回告通知时刻。字段也接受 `correction_of`/`target`、`statement`/`correction`、`notify_at`/`notice_time` 等别名，或 `{"correction": {...}}` 嵌套对象。待审版本也可用 `link-correction`（别名 `attach-correction`、`associate-correction` 等）补挂关联。
- 复核 `review` 一次批准同时落定两道门：新稿仍按原 `embargo` 向新场次授权受众交付；回告按 `notice_at` 向旧读者投递。批准时按“同一旧发布”分配单调的获准顺序 `order`；复核正文可带 `notice_at` 调整通知时刻。驳回的关联不产生回告。
- 回告名单只包含**真实领到过所指旧发布正文**的分站：中心依据该站各代次队列中未被掩码且被确认范围覆盖的签收认定。退出原场订阅的站仍在名单内；只有发送记录（offer）、从未应用收件的站不会产生任何回告事件，也不会从其投递流中得知两场关联。
- 回告可以早于新稿刊发。到点后中心在每次推进、领取出口和确认入口投影回告；晚到的原稿持久确认（补交回执）一旦把新站纳入名单，`confirm` 与随后的领取会立即补发，交接目录与 socket 同步路径同样适用。密钥轮替/恢复产生新代次后，回告仍按同一站编号归因并在当代次流重新投递；旧代次回包通不过当代次签章核对，也不能推进当前水位。
- 每条回告携带稳定的 `notice` 编号、`order`、`target`/`target_revision`（旧稿编号与发布版本，不依赖可变标题）以及本站该旧发布的收件代次/序号坐标。分站用 `edge notices`（别名 `edge corrections`/`callbacks`/`errata`，或 Python 侧 `Edge.notices` 等方法）查阅本机保留的全部说明依据与 `notice_marks`：同一旧发布以**最新获准且已拿到**的说明标记原稿；晚到的最早勘误（较小 `order`）只留存、不覆盖后来获准的标记。仍在架的旧稿经 `edge list`/`edge read` 会带 `outdated` 与获胜说明；回告处理不删除其他在架资料。`edge read <notice编号>` 也可直接查阅单条回告。
- 审核证据三类分开可查：`desk-delivery` 按旧稿编号看旧稿实收、按新稿编号看回告帧与新稿帧各自的 `confirmed_payload`；`correction-evidence`（别名 `notice-delivery`/`correction-receipts` 等，参数 `desk` 加 `correction` 或 `target`）聚合某站的 `old_receipt`、`notices[].confirmed_payload` 与 `new_delivery`；`corrections` 办理查询列出关联、双时刻、获准顺序与名单/投递/确认计数。`hub inspect` 会核验回告链路、顺序唯一性和“收件名单”隐私边界，`edge inspect` 会核验回告依据与获胜标记。
- `python3 -m pressmesh demo-correction` 用合成数据演示两场更正同一发布、退订旧读者仍收回告、仅发送记录站被隔离、顺序覆盖与三类证据。

## 数据边界

HMAC 为已登记双方核对消息真实性和完整性。投递文件、数据库和检查点含明文，必须由本机账户与私有路径保护。中心数据库及其备份包含登记材料，仅供管理者持有。程序只公开本机领取和确认接口。凭据撤销或轮换后，旧端不能领新件或推进新一代水位。断线终端已收到的正文至多按现有签章读期显示。中心撤回无法删除外部已抄录、已导出或已交接的副本。
