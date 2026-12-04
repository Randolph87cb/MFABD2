# 2026-12-04 每日结算迁移续作验收证据

本报告接续 [首轮盘点](daily-settlement-migration.md) 和 [独立复核](daily-settlement-review-2026-12-04.md)。
用户要求继续直到核心迁移完成，允许把项目合并；天赋神药预算答复为“300以内”，按每游戏日总额不超过300解释。
当前启用的合并路径只允许**明确零费用领取**；收费批次、合并战斗、自动派遣继续关闭。
这不授权刷新、购买体力、改队伍、打未通关关卡解锁、额外储备资源或公会内容。

证据根：`logs/manual/settlement-migration-continue-20261204/`，下文相对日志均位于该目录。
首轮仍为 `logs/manual/settlement-migration-20261204/`。原始失败均保留，不用命令退出状态替代业务验收。
本轮未运行整套日常、未使用force/强制阶段、未手改每日状态、未改计划任务或参考仓库。

## 完整盘点与正式归属

基线已回看12月3日 `145323/summary.json`、`150716/summary.json` 及 `150501-334394/client.png` 教程。
本轮实际PC为v2.40.16、2304×1296，登录正常、无维护遮罩；不能把教程初图列出的项目等同于全部旧日常已迁移。
正式计划仍17阶段，fast/detailed及4类每轮奖励重查语义不变。`partial/missing`表示历史业务覆盖程度，不等同于本次UI迁移失败。

| 原阶段／项目 | 新版位置、资格与费用 | 正式行为、今日进度及证据 |
| --- | --- | --- |
| start | 原启动／主页；唯一窗口、版本与维护先采样 | 本轮复用/启动精确游戏PID29236，实际主页可操作；最终须精确关闭并核对窗口为空 |
| quick_hunt：狩猎场 | 每日结算首行，已解锁1.野猪洞穴·中游，6免费米饭/次 | `settlement_hunt`两帧MAX30、单次输入、实际奖励、米180→0；`live-hunts`，独立completed |
| quick_hunt：金币／史莱姆 | 每日结算哥布林遗迹／史莱姆王国，和狩猎共享米饭 | 保持0次；狩猎优先后无足够免费米饭，只读核对，不购买、不启用历史未实现航线扫荡 |
| quick_hunt：圣石洞穴 | 每日结算第四行，已解锁风之洞穴·极难，6免费火把/次 | `live-hunts-resume` MAX10、奖励300绿色圣石、火把60→0；标题图标OCR合并造成pending，`live-hunts-reconcile`只读原奖励+两帧耗尽完成，无重打 |
| equipment_daily | 历史未实现制作/炼制白名单 | 不适用本次迁移，继续missing，不启用 |
| free_gacha | 每日结算服装/装备两行，仅免费项；10种/9种显示完成 | `settlement_batch`统一领取回执；今日实际批次后均完成；正式免费抽卡回执跳过，禁止回旧路再抽。非零/未知批次仅在无意图前回家后保留原免费入口 |
| chapter_collection：吸收 | 原游戏卡珍藏集→第1章→普通安全卢戈镇 | 导航标题置信度误拒已修，仍精确匹配卡面。`live-chapter-cooldown`生产runner两帧还剩2天，安全skip并回家，没有施放 |
| chapter_collection：探查 | 同地图采集0/3→第3技能页初级探查费用2，只读 | `live-probe-recheck`前后0/3、药剂1237463不变，无cast；末次返回丢点击失败。`probe-readonly-exit`重新核对原图、当前同地图后经新返回函数恢复页签1并回主页；不把原失败改成成功 |
| arena | 每日结算→挑战玩法→镜中之战“立刻前往”→自动战斗 | `settlement_arena`验证免费酒ON、后台OFF、倍率1/次数1/费用1。实际一次DEFEAT，免费酒46→45，勋章12462→12471。原回家失败pending；`live-arena-reconcile`只读对账后H返回completed，无重打；旧auto-start消费入口关闭 |
| season_activity：普通战斗 | 赛季共同菜单→普通→已三星第5关；已有资格才开快速战斗 | 普通1无快速按钮，默认普通6未通关不能解锁；只选择已三星普通5。免费AP开关ON、MAX5费用5，取消不消耗；一次实际输入AP5→0、活动币100→1100，实际奖励1000（预览500后+100%）。主页余额不变，独立completed |
| season_activity：魔兽 | 仍走赛季原共同入口，只读时期和队伍锁定 | `live-mamono-readonly`两帧准备期、距开始5天、三队锁定，回家skip，未战斗；不优先开发追踪者 |
| weekly | 小屋四赞、街机访问、末日之书仍走原入口；按游戏周去重 | 当前周2026-11-30六份completed均保留，`weekly-receipt-audit/results.json`六个原runner全部skip，无任何输入；不重打已完成周常。周常钓鱼仍历史未实现 |
| daily_claims：营业额／常客／渔笼 | 每日结算，餐馆Lv30/渔笼Lv3，免费手形按钮 | 首轮各一次独立意图和奖励闭环；本轮批次只处理不同时间的新累积。未来零价合并回执覆盖组件，部分coverage不能短路其它经营项；同一奖励不再走旧经营路 |
| daily_claims：装饰币 | 每日结算餐馆箭头→原餐馆余额页 | 首轮正式runner实机17310/20/20并回家；本轮在狩猎耗尽后的灰色标题布局再次定向复核，结果记于本报告末尾；只读，不拾取/升级 |
| daily_claims：祈求／玩法已得奖励 | 每日结算玩法奖励：派遣6、恶魔城1、末日之书1、广场1 | 实际首次批次均变0，属于已得奖励领取，不是新派遣或战斗。祈求原入口读取共享回执后skip；末日“领取”不等于重新授权每周战斗 |
| task_rewards | 新结算任务行可随批次领取；原每日/每周页继续每轮重查 | 首次批次日6/6、区间3/3；周9/13、区间3/3。竞技场后新增周任务，`live-task-recheck`实际领取，周10/13。以后仍重查，不被batch completed永久屏蔽 |
| activity_rewards | 原活动页与红点列表 | 首次因底部clipped卡片读不到名而失败；只滚动完整显示后选择，原身份/费用/上限不变。`live-activity-visible-card`11:40:06实际处理4项、回主页并确认活动红点消失 |
| pass_rewards | 原通行证与任务页 | `live-pass-recheck`实际领取3张带红点卡片，滑动4次后回家；未购买通行证 |
| mail_rewards | 原普通/商品邮箱 | `live-mail-recheck`普通邮件领取、商品无标记，回家；保留每轮重查 |
| roguelike / arbitrage / full_map_collection | 历史未实现 | 继续missing，不扩展本轮范围 |
| close_game | 计划中的历史模块仍missing；监督器有精确收尾 | 本轮使用授权CLI精确关闭游戏及本轮新增启动器，最终证据另记，不改任务计划 |

公会全部排除。好感、制作、烹饪、餐馆升级、装饰币拾取、周常钓鱼及其它历史未实现项目均不因新版出现入口而启用。
参考仓库 `.external/MFABD2-reference` 仅对照Daily、QuickHunt、Event及Weekly业务语义，不修改，不照搬移动坐标。

## 一键进行范围、费用与去重

一键按钮**直接执行**，没有单独选择/确认框。选择发生在各行数量控件；本轮不开发合并战斗。
10:17:51输入后约8秒出现38类奖励，未观察到可取消窗口，因此自动化按不可重试输入记账。
玩法的“自动派遣”说明明确：领取后重新消耗天赋神药派遣，角色优先黛安娜、奥尔施塔因，余额不足才中断。
本轮已关闭该开关；**关闭后仍缓存显示30，不能用缓存头余额判断实际扣费**。

首次批次控制图 `101751-*`、`101759-*`、`101817-*`、`101842-*`：狩猎已耗尽，服装/装备、经营新累积、已得玩法和任务一起结算。
页面头药剂保持1235513，但主页实际191646/121903163/1236063，相对前值净药剂+550。
奖励可能抵扣费用，故此38类批次记录`fee_verified=false`，不宣称费用0；当前历史coverage仅free_gacha、plaza_prayer、earned_content。
经营已有各自晨间回执，任务继续重查，狩猎已有独立输入，不能据此回执重打。

为拆开费用与奖励，11:24做**一次必要纯经营新累积**零标价审计，未重置batch或晨间单项状态：

- `112402-580333`顶部四战斗完成且米/火把0；`112420-473996`底部抽卡/玩法全完成、玩法计数全0、任务灰（6/6、3/3、10/13、3/3）、助手锁定，footer无价格。
- 输入前独占写 `state/daily_settlement_fee_audit/2026-12-04.json`；`112455-144229`仅一次batch输入。
- `112501-704447`实际3类：食物324、金币4980、渔币63，**无药剂奖励**。
- `112527-757467`、`112536-331963`两帧经营按钮禁用，累积计时缩短；客户仍完成/不待领。
- `112544-057405`、`112553-449942`两帧主页：191646/121908143/1236063。金币精确+4980、药剂不变，证明这个零价批次实际费用0。

生产batch只支持这个零价领取能力：四战斗完成、米/火把0、两帧完整来源、免费手形、助手仍锁、价格栏无数字且价格区域逐通道空间方差<3、亮色空白。
非零/未知费用、战斗前置未满足只在未建立意图且无消费输入时返回主页skipped，然后独立免费抽卡继续。
输入前独占batch意图；奖励丢失、计数未清、常客只变灰未完成、计时未重置、余额下降、跨日均保留pending，不能fallback。
完成须经营两帧、底部两帧、主页两帧及证据文件存在。相同奖励只有batch或单项的一个实际执行归属。
所有组件先扫描任何日未决batch；completed coverage按具体项判断，不能以部分经营coverage跳过整个family。
`free_gacha`、`daily_claims`在计划中描述新入口，任务/活动/通行证/邮件仍每轮重查。

`live-formal-receipts/results.json`实际调用正式免费抽卡包装、经营、祈求、竞技场和赛季，全部返回已有回执skip；没有新的领取或战斗输入。
`live-batch-same-day`也保留早期同日只读skip。没有为自动正向测试重放当天已耗尽业务；自动首次消费用同守卫的单步PC闭环及状态模拟支撑。

## 识别与状态测试

仅选择受影响路径；没有全量回归。以下用例数不把重复执行相加。

| 证据文件 | 实际结果与边界 |
| --- | --- |
| hunt-final-replay.txt、hunt-title-retest.txt、batch-review-fix-tests.txt | 狩猎真实图/正式quick入口、灰色标题修复、pending只读对账；对应已记录结果2/1/9项OK，9项含早期batch，不能当当前新batch全量结果 |
| season-state-tests.txt、season-source-gate-test.txt | 5项、1项通过：完整runner正向与奖励/增量/余额/跨日/独占失败；滑动后完整来源守卫。`live-season-source-wait-audit`实际从主页等待列表稳定、选5、AP0两帧并回家，未开战 |
| arena-tests.txt、arena-row-retest.txt、arena-state-tests.txt | 2/1/2项通过，原生免费ON/OFF（自动跳过仍ON）负例、1次费用/资源、完整状态与pending、零酒安全退出 |
| zero-batch-tests.txt | 初次4项中价格栏失败：RGB三通道底色不同，被错误混用为“空间方差”，保留失败 |
| zero-batch-retest.txt、zero-footer-retest.txt | unittest分别4项OK、1项OK；PowerShell把stderr包装为NativeCommandError/PTY退出1，不能称包装命令退出0。修为逐通道空间方差，灰色无奖励与亮色可执行费用条分开 |
| batch-review-final-tests.txt、batch-final-state-tests.txt | 各3项、子进程returncode0：常客未完成pending、费用未知/前置/无奖励无意图、独占/跨日/奖励/余额失败不重放，部分coverage只跳对应项及正式fallback门 |
| activity-flow-tests.txt、activity-clipped-tests.txt | 17项、2项returncode0，后者包含实际clipped图与“先scroll后select”流程，不降低卡片身份或费用门 |
| chapter-nav-tests.txt | 初次3项1fail/1error：新增fixture文件名引用错误，旧0.94低置信负例与导航新0.90门不一致；都保留 |
| chapter-nav-retest.txt | 修正文件名及0.89负例，2项returncode0；缺标题、重复、错位、遮挡、邻卡及未知页仍拒绝 |
| probe-recovery-tests.txt | 7项returncode0，完整只读流程、费用/余额变化、非空槽、每步失败，及当前同地图一次返回恢复；未决地图计数变化/未知页不重试 |
| formal-plan-final-tests.txt | daily_plan与经营Journal全部通过，但所选不存在的QuickHuntDailyIntegrationTests造成整体returncode1，保留选择错误 |
| formal-quick-retest.txt | 改选实际QuickHuntRiceTests对应正式集成用例，1项returncode0；不再回退旧quick输入 |
| show-plan-fast-utf8.json、show-plan-detailed-utf8.json | 正式`--show-plan`退出0，完整17阶段、实际runner及四类重查可见；只读，不运行日常 |

最初狩猎、洞穴、竞技场、赛季及探查的识别/返回失败均存在原目录；后续修复只认新证据，未删除原失败。
赛季最新正向消费仍为普通5已三星／免费AP5，竞技场最新真实结果为DEFEAT；不声称覆盖未通关解锁、改队伍、额外消耗或本轮未实测的胜利分支。

## 独立复核与最终收尾

用户要求的delegation-orchestrator独立只读复核由`/root/batch_review`完成，未操作游戏、修改文件/状态/Git或再委派。
分轮发现的批次、赛季P1/P2及关闭证据见 [复核记录](daily-settlement-review-2026-12-04.md)。截至本节写入时，最后一次复审无新的P0～P2阻断。
探查采用原只读结果加失败后分段恢复，不把原runner整次写成成功；batch自动首次正向未为测试再消费，此边界保留。

装饰币续作保留第一次返回失败：`live-decor-after-hunts`餐馆箭头点击未生效，仍在结算页，没有领取。
`enter_settlement_restaurant`增加一次有限导航恢复，只有新截图仍为同一结算页、资源和餐馆行位置不变才允许，未知目标页不重试。
`live-decor-navigation-retry`11:54:11～11:55:22正式runner成功：两帧余额17370、每日20/20，回主页，未领取/消费；
本次不是重放晨间经营奖励。`final-navigation-accounting-tests.txt`2项returncode0，包含来源页/资源/行位置变化拒绝重试，及batch意图中的fee_verified仅在完成后置证据后为true。
`shared-recognition-final-tests.txt`2项returncode0，原经营正常/灰色/遮挡/费用图案/奖励回放均通过。

最终主页 `control/2026-12-04/115707-789525/client.png`：钻石192046、金币122027143、天赋神药1237463。
`115718-645904` CLI close退出0、精确关闭原PID29236；`115737-432311` status退出0、window=null。
`cleanup.json`启动器集合`helpers={}`，没有其它进程终止；每日状态SHA256仍为
`6A3EA42D7E04629042FF743AE9EDFFE73EE5A2BE7B9DE7B977284323ED97729F`。
参考仓库干净，`final-journal-audit.json`当日所有结算组件均completed，无遗留消费pending。
项目相关Python编译与`git diff --check`通过；原有无关状态/参考/日志不提交。

`batch-native-final-tests.txt`最后补查实际原生的免费抽卡/玩法6、1、1、1/任务可领来源、零价经营前后与收费预览拒绝，1项returncode0。
为对齐已改变的公共入口，旧竞技场全流程测试改验证委托新journal及失败不回旧路、旧auto-start始终禁用；
原免费抽卡内部测试隔离真实磁盘batch回执，另测公共免费抽卡与祈求不能绕过pending。
`public-route-contract-tests.txt`13项returncode0；`season-formal-contract-tests.txt`1项returncode0，赛季正式集成验证run_season_quick再魔兽只读，保持partial与失败传播。最后独立复查确认测试维护无新增阻断。

最终独立整体复核结论已写入[复核记录](daily-settlement-review-2026-12-04.md)：无尚未关闭P0～P2，当前启用范围可交付。
**核心迁移业务验收通过**：完整盘点、受影响旧能力安全执行/跳过、符合资格的免费战斗闭环、正式去重、收尾和独立复核均具证据。
关闭的费用不明/非必需功能由已验证单项和原有免费路径保障，不阻断原日常；历史未实现范围不扩展。
提交推送核对完成后，才生成本地acceptance.json绑定实际完整SHA和本报告/复核路径，交由调度核验恢复未来第一次08:30。
开发线程不启动旧日常或改计划任务，凭据与progress/日志/状态不提交。
