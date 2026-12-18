# 三层存储、支柱之间的图与下钻讲解

[English](explain.md)

## 三层存储

库可以只存三层：领域、支柱、卡。分类文件里没写 `topics` 的支柱，卡直接放在支柱下。这样的支柱有一个隐含的主题，名字就是支柱名：读分类的程序都看得到它（放卡、书架、复习顺序、录入的检查照旧），存下来的东西都不写它：卡没有 `topic` 一行，登记表里没有，分类文件里也没有 `topics` 列表。自己带主题的支柱仍是四层；两种支柱可以在一个库里并存。

三层的支柱下，录入不收新主题；地图页直接列卡（没有主题小标题，页面预算够时只有一页）；导出时这个支柱不再分小节。

把一张地图改成三层：

```sh
sb flatten --domain <slug>            # plan: what changes, and the topics each card had
sb flatten --domain <slug> --apply    # one recoverable transaction
sb recover <job> --rollback           # every byte back
```

每个主题变成所在支柱的一个分节，按卡 id 写进分类文件，支柱页上的小标题照旧。它只改：分类文件的 `topics` 列表与 `sections`、每张已分类卡的 `topic` 一行（卡的其余字节不动）、它们在登记表里的 `topic`、地图页。新地图不再有的支柱页会删掉，原字节留在回滚日志里。结果里的 `topics_before` 记着每张卡原来的主题。

## 页变长时

线定在生成的页上，不定在层数上（`secondbrain.pagelines`）：没有小标题的支柱页列到 25 项还扫得过来，地图页列到 9 个支柱（每个支柱一行比一张卡的一行说得多）；有小标题的页，至多 15 个小标题、每个小标题下至多 40 项。页不再按位置切成 p1、p2；只有过了 400 项的安全线才切，在分节之间切（只有一节本身就过线时才在节内切，报 `section_over_safety_line`），各部分的页名与地图页上的链接写它的首节到末节，并在 `sb refresh` 里报 `page_over_safety_line`。这些数是“再看一眼”的信号线，由树测试的读数调，不是上限。

已分节、多于 25 项的支柱页是一份大纲：标题下是面包屑（地图 › 组 › 支柱）和这一柱讲什么；然后是按学习顺序的本页目录（每节写张数；`[maps] representatives` 打开时，再写两三张代表卡，取被指向最多的，写纯文字）；再是每节的小标题、节总领和缺省收起的折叠块（`> [!note]-`），块里是这一节的卡；页尾是地图页上的上一个、下一个支柱。Obsidian 从卡返回时回到页顶；节收着，读者展开那一节就能接着看，不用在长列表里翻。模型直接读 Markdown 时仍读到每一行卡：给它省字的是目录，不是折叠。不到 26 项、或只有一节的页照原来的写法。分了组的地图页，页首也有一份各组的目录。节、主题、组的小标题里去掉链接带不了的字符（`[ ] | # ^`，各换成空格），目录照同样的字链接它。

节内的卡、四层支柱每个主题内的卡、不在任何节里的卡（三层支柱的卡都是）各自按学习顺序排（`secondbrain.ordering`）：一张卡排在它依赖的、它是其一部分的、它是其例子或步骤的、它所测试的、它从中推出的卡后面；关系定不了的，同一组里被更多卡依赖的在前，再照地图原来的次序。不在任何节里的卡之间有环时，报一条不带节名的 `page_order_cycle`。节照分类文件里的次序；只有两条以上关系说某一节建立在后面一节上、反方向一条都没有时，页上才把它挪到那一节后面，`sb refresh` 在地图的 metrics 里逐条列在 `section_order_fixes`。复习队列的次序和 `sb status` 数的学习顺序环，仍只读 `depends_on`、`follows`、`required_by`、`precedes`。

`sb status` 在 `pages.over_line` 里列出过线的页（最严重的在前，带 `sb regroup` 命令），在 `pages.retire` 里列出空的分节、支柱组和支柱，在 `pages.balance` 里列出多于 150 张（`large`）和少于 8 张（`small`，附关系最多的兄弟支柱）的支柱；均衡只报，不改、不拦。`sb regroup` 走“成批判、原子落地”的闭环，从最便宜的动作起：

```bash
sb regroup --scan                                              # pages past a line
sb regroup --pillar <pillar> [--domain <domain>] --executor api --apply   # a pillar page
sb regroup --map --domain <domain> --executor api --apply                  # a map's root page (its pillars)
sb regroup --home --executor api --apply                                    # the home page: group the domains
sb regroup --home --scan                                                    # is the home page past its line
sb regroup --retire [--domain <domain>] --apply                            # empty sections, groups, pillars; no model
```

**在 `--executor host` 下**（插件的缺省模式），`sb regroup` 像别的作业一样把方案和复核交给宿主的子代理：每个运行用
`sb job submit` 交回答案，再跑 `sb regroup --job <id> [--apply]`。这条路能做 `section`（分节装得下的支柱页、领域的地图页）
和 `keep`（首页也是）。拆柱（`split_pillars`）和拆新领域要在同一次运行里过组名气味检，交接答不了：所以分节装不下的页（多于 400 项），
运行在写方案之前就被拒；在 host 下用 `--plan` 给的拆柱方案、用 `--job` 续跑的拆柱作业，也照同样的话拒（分过节、多于 150 张的支柱可拆但不必拆，host 下照常运行，只拒拆柱的答案）。这样的页，
在配置文件（`$SECONDBRAIN_CONFIG`，没设时 `~/.config/secondbrain/config.toml`）里设 `[executor.reviewer]`，
用和 `[executor.producer]` 不同家族的模型，再用 `--executor api` 跑；`[explain.reviewer]`、`[export.reviewer]`
设了的话，`sb regroup` 先用它们（[configuration.zh-CN.md](configuration.zh-CN.md#regroup)）。

程序先冻结证据：页有多大、过了哪条线，领域的问题和各支柱，这个支柱的 `why`，全部成员卡（本域卡加跨领域指针卡的标题、本质和现在所在的分节；分过节的页上，不在任何节里的卡列成一个叫“（未分节）”的节，拆柱时也能整节点它），以及 Louvain 提示分组；可拆的页还带上各节之间的关系密度和两三个整节切法候选（`cohesion`）。模型给一个决定：

- `section`：页内小标题（支柱页的分节、领域页的支柱组），只改分类文件；
- `split_pillars`：**按内容**拆成兄弟支柱。分过节、多于 150 张卡的支柱页可以拆（`pagelines.PILLAR_SPLIT_FROM`；页过 `pillar_cards` 这条线，`split_allowed` 为真），分节装不下这一页时也可以拆（多于 15 × 40 × 0.8 = 480 项，真实的分节不会个个满，且不超过 400 项的安全线：过了安全线，分得再好也会被切开）。没分节的先分节。原有分节跟着卡走。每个新支柱写明为什么这几节在一起（`together`），以及和兄弟在内容上有什么不同、点名至少一个兄弟（`apart`；只说“太大、太长”的退回）；每个新支柱 30 到 180 张（`PILLAR_MIN`、`PILLAR_OVERSHOOT`；150 到 180 张的要在 `argument` 里点名它并写为什么不再拆；更小的只在它是整节、又和本页别处都不相连时可以）；切法要过**密度比检**：每个新支柱内部的关系密度，至少是它对任何兄弟的密度的 3 倍（`SPLIT_COHESION_RATIO`；每百对卡的关系数，`secondbrain.cohesion`），本页每张卡平均不到 0.5 条关系时只报不拦。程序候选只是提示：只靠关系复现不了按内容的切法，所以由模型判、另一家审。几节是同一件事的几段（一段长证明、一个流程的前后步）就不拆：审核说“内容一体”时，程序把卡留在一个支柱里、作本页的节，并记一条 keep，不再让模型重答；
- `new_domain`：照旧只在分节装不下这一页时。拆柱或拆新领域执行前先过**组名气味检**：另一家模型只拿到新名字和一句说明，把抽样的卡分进去，每个名字 10 张或全部；低于 `[regroup] smell_pass`（0.8）就改成页内分节（或本页原有的节，按组排），分节也装不下就 `keep`，理由记下；
- `keep`：理由加 `revisit_when`。

关系分不出两种切法谁好时，照库主人自己的判断。主人在 `_data/secondbrain/regroup_hints.md`（`[layout] data` 下）写一次，每条一个列表项，别的行是备注、不读：

```md
- together: Topic A, Topic B
- alone: Topic C
```

（中文也可以写 `- 放一起：主题甲、主题乙`、`- 单拆：主题丙`，两种语言在哪个库里都读；词之间用逗号或顿号）。一个词指名字里含它的节；没有节名含它时，指标题含它的卡。`放一起`：拆的那一页含其中两个以上的词时，它们的卡留在同一个新支柱里。`单拆`：这些词的卡在同一个新支柱里，这个支柱除了不在任何节里的卡，不放本页别的卡。和这一页有关的偏好进这一页的包（`owner_hints`，带每个词在本页指到什么），写手和审核都被告知照它；拆柱或拆新领域违背了哪条，程序退回并写明是哪一条；`section`、`keep` 不切支柱，不受它管。没有这个文件时照旧。`sb status`（`regroup_hints`）和 `sb regroup --scan`（`hints`）列出在哪一个支柱页上都指不到东西的词（那里的节名、主题名、卡的标题都不含它），读不成偏好的列表项（`unread`），以及每个词在哪些支柱页指到东西、按节名还是按卡标题（`terms`：`by`、`sections`、`cards`）。写完文件先看一眼：一页上没有节名含某个短词时，它会按标题指到这一页的几张卡；这时一条`单拆`就要这一页拆出一个只放这几张卡的支柱，写手可能做不到（`sb status` 用 `regroup_hints_title_hint` 提醒）。词照节的名字写，就只指节。偏好不写进分类文件：`sb curate` 会整个替换分类文件的支柱，拆分会给支柱改名；偏好指的是内容，比这两样活得长。

答案经程序核（不许“其他”类名字、每个成员恰好一处、结果页不过线、不跳档、节按学习顺序：有两条以上关系说某节建立在后面一节之上、反方向没有，就把它挪到那一节后面，记进 `program_fixes`）、复核后经 `placement` 单事务落地，`placement_log.jsonl` 记下结构改了什么（拆柱时还记每个新支柱的 `together`、`apart`、密度，以及切法的密度比）。

**首页**按目录（catalog）里的每个 track 一个小标题列领域。一个 track 多于 9 个地图（`HOME_TRACK_ITEMS`）时首页过线（`track_items`；`sb status` 列出它并给 `sb regroup --home`）。`sb regroup --home` 把每个领域（地图名、问题、卡数、前 8 个支柱）交给模型，模型答 `section`（3 到 9 组，每组一个名字和一句为什么，每个领域恰好一次，同一地图的领域在同一组）或 `keep`。`section` 只改写目录的 `tracks`（与旧 track 同名的组沿用旧 id，否则 `t1`……），目录别的部分不动，和 `HOME.md` 在同一事务里写。以库里的目录为准：建库用的目录文件（`sb init --catalog`）不会跟着改。

### 手动挪卡：`sb repillar`

`sb repillar` 把卡改放到同一领域的另一个支柱下，支持 `--ids` 点名或 `--plan` JSON 计划：

```sh
sb repillar --ids <id> <id> --to <pillar> [--why "<text>"]   # by hand; a new pillar needs --why
sb repillar --plan <file.json>                               # {"pillars": [{"name", "why", "ids"}]}
sb repillar --plan <file.json> --apply                       # one recoverable transaction
sb recover <job> --rollback                                  # every byte back
```

过线支柱的自动重分配请直接用 `sb regroup --apply`。没有分进任何组的卡（`scattered`）留在原处（`kept_in_place`）。这个命令不判内容，不问模型。一次事务只改：每张挪动的卡的 `pillar` 一行（原来有 `topic` 一行的连它一起；其余字节不动，计划逐行核对），登记表里同样的字段，分类文件，地图页，`HOME.md`，以及已有的当天复习页。新支柱直接放卡，排在卡原来所在支柱的位置，后面的支柱各往后挪一号。挪完没有卡的支柱连同它的页一起去掉；原来就没有卡的支柱不动。程序不写的页面里还提到要删或要改号的页时，什么都不写，结果里列出这些文件。`sb relocate` 把卡挪到别的领域；`sb domcreate` 建新领域，并在同一事务里去掉它挪空的支柱。

## 页上的说明文字：`sb guide`

读者（Obsidian 里的人，或读 Markdown 找一张卡的 agent）在每一页都要选下一步去哪。`sb guide` 写帮他选的几段短文字，
每段带上写它时依据的指纹，只重写对不上的：

- **每个支柱**：它不讲什么、去哪个兄弟支柱看（`not`、`not_to`），和两三句总述（各节怎样一节建在一节上）。支柱的
  `why` 仍是“讲”的那一句。领域页上支柱行写成 `NN·名（n 卡）· 讲：<why>；别于<not>（NN、NN）`：`not` 是一个短语
  （中文至多 25 字，英文 80 个字符），至多点两个兄弟，点读者最容易认错的那一两个（写手拿到的兄弟按两边卡之间的关系数
  排），页上写它们的编号。agent 会读领域页的每一行；短语长、兄弟全名都列时，21 个支柱的领域页读的 token 是它取代的手做页
  的四倍。支柱页页首是“讲／不讲”（兄弟支柱写名字、带链接）和总述。同一次拆分出来的兄弟互相点名：后写的那个会被告知前一个
  点了它，必须点回去（同一次拆分有更多兄弟点了它时，可以多于两个）。按以前较宽的上限写的范围句算过期（`sb guide --scan`
  的理由是 `limits`），重写之前不上页。
- **每张卡**：深浅级，1（入门）到 5（进阶），节内（或四层支柱的主题内）的卡关系定不了先后时按它排（没写级的按 3）。只给小标题下的卡定级：不在任何节里的卡、三层支柱的卡不定级，只按关系排（关系定不了的，被更多卡依赖的在前，再照地图原来的次序）。写支柱说明时，写手拿到的是这一页的小标题（分节，或四层支柱的主题），照页上的次序；它们换了次序，总述就算过期。
- **每个领域**：一段组织思路。照写、照存；只有 `[maps] organisation_paragraph` 打开时才上领域页（缺省关）。
- **首页每个领域**：张数后面一句范围说明，写它讲什么、和相近的领域怎样分。写手拿到每个领域按卡数排的前 5 个支柱和卡数，
  提示词要它一句话盖住这一域最大的几块，不只写其中一块：只写一块时，问题落在别的块上的读者会走进相邻的领域。以前写的首页句子
  会重写（`sb guide --apply`）。

领域页不再显示分类文件里的叙事：它是照当时的支柱写的，拆分以后对不上号。叙事仍留在分类文件里，给 `sb curate`、
`sb explain` 和 `sb export` 用。HOME 和每个领域页在领域列表或支柱列表之后，用一行“拿不准从哪走：……”（`[maps] organisation_link = "top"` 时在标题下一行，写成“先读一页：……”）链接“这个库怎样组织”页（`[layout] organisation`，缺省
`ORGANISATION.md`）：几层、几条线、拆分与学习顺序怎样定，找卡怎样走、agent 先读哪几行，以及每个领域最近一次拆分的
依据。它由模板和地图页一起生成，不调模型。HOME 只在这一页已经有了（或同一次写入会写出它）时才链接它：`sb refresh` 还没写出组织页的库，HOME 要等那之后下一次写（`sb docs`、`sb daily`）才有这一行。

说明存在 `_data/secondbrain/guide/maps/<地图>.json` 和 `guide/home.json`（地图单放一个文件夹，地图叫什么名字都不会和首页的文件同名；早先的版本直接放在 `guide/` 下的文件，`sb status` 会列出，`sb refresh --apply` 或 `sb guide --apply` 把它挪过去），不写进分类文件（`sb curate` 会整个替换分类文件的
支柱）。支柱的说明在这些都没变时算新：支柱名、why、各节名、兄弟支柱的名和 why，且新旧成员的重合度不低于 0.8
（Jaccard），所以录入几张新卡不会触发重写；卡的级在标题和首句没变时算新；组织思路在各支柱、分组和卡数（取到十位）
没变时算新；首页一句在这一域的问题和支柱名没变时算新。页上只显示新的说明；过期或没写过的，页面照没有它时的样子。

```sh
sb guide --scan                       # 列出过期和没写过的；不调模型
sb guide                              # 列出一次运行要做的 job；不调模型
sb guide --apply                      # 写：先各支柱，再各领域的组织思路，最后首页
sb guide --domain <d> --apply         # 只写这一域和它在首页的一句
sb guide --pillar <p> --all --apply   # 不管新旧，把这个支柱的说明重写一遍
```

一个支柱一个 job（各节、每张卡的标题与首句、卡之间定先后的关系、兄弟支柱），一个领域一个，首页一个。程序核每个答案
（长度；`not_to` 只点同一领域的兄弟支柱；同一次拆分的兄弟点了本柱就要点回去；每张卡恰好定一次级，取 1—5；文字里不出现
卡 id 和链接；首页每个领域恰好一句）。另一家模型逐项审；退回的交回写手改，次数照 `[review] max_repair_rounds`；改完仍
不过的那一项不上页、记下来（`sb status` 的 `guide.unresolved`；`sb guide --all --apply` 再试）。每个 job 把它的文字、
说明文件和它改到的页在一次事务里写。写手和审核是 `[guide.writer]`、`[guide.reviewer]`，没设时依次用 `[explain.*]`、
`[export.*]`、`[executor.*]`。

`sb status` 报 `guide.stale`（过期的项数）和 `guide.unresolved`。`sb regroup --apply` 改了某个领域以后，同一条命令接着
用说明的模型对这一域跑 `sb guide`；用 `--plan` 时只说哪些过期、该跑哪条命令。

## 支柱之间的图

一张卡只在一个支柱下，所以一张地图的支柱是一串列表；卡之间的关系跨支柱、跨地图，把支柱连成图。每张地图的首页有一节“支柱之间的连接”：每对支柱之间的卡片关系，按类型计数（`→` 有方向，照关系读：左 `depends_on` 右；`↔` 没有方向）。别的地图的支柱带上地图名。每个支柱页写出与它相连的支柱。

## 下钻讲解：`sb explain`

```sh
sb explain "<concept>"                    # its best card; or a card id, a pillar, a domain
sb explain --pillar "<pillar>" [--domain <slug>]
sb explain --domain <slug>
sb explain "<concept>" --executor api     # [explain.writer] and [explain.reviewer]
```

程序先为概念建一棵树：领域、支柱、卡，再沿卡的前提与组成（`depends_on`、`has_part`）往下到基础卡（`--depth`，默认卡下 3 层；`--max-children`，默认 5）。第二次碰到的卡只写成“见上”，指向它已在的位置。整个支柱会按关系切成几组相关的卡。树只是视图，不存，存储仍是三层。

写作者给每个节点写一段：`explain` 按读者此刻的层次讲这个节点，并点名每个子节点、说它补上什么，让下一步往下走得通；`recap`（有子节点的）是读完子节点、往回走时读的一句话，把子节点串回这个节点。程序核每一段：每个节点一次、每个子节点都点到、有回到高层的一句、长度。另一次运行的复核者（API 模式下是另一家模型）按卡片内容逐节点判；判“改”的节点在复核规则允许的轮数内退回写作者。轮数用完仍没过的照样写出，带标记，不丢。宿主模式与别的维护任务一样交包（`sb job advance`）。

页面（Markdown 与 HTML，写在 `[layout] articles/explain/` 或 `--out`）有两部分：

- 下钻讲解，从上到下（HTML 里每层可折叠）；作为桥的一端的卡，在它那一行里写出同一概念还在哪个领域用到、那边讲的是什么（同一个概念用 `same_concept_as`，只是相近用 `similar_to`：写窄卡的本质；桥上写了两边差在哪的，也写出来）；别的领域挂着指针指向的卡，写出“那边只挂指针，讲的就是这里”；只用指针挂着别的领域概念的支柱，写出正本卡在哪、讲什么。这些行由程序从卡和指针行拼出，不要求写作者写；
- 复习路径，从下到上：卡上复核过的问答，前提在前；每学完一组子节点，回到它们的上一层读那句串起来的话，最后回到领域。带桥或指针的卡，在它那一步也有同样一行（“跨领域：……”），复习时把这个概念和它在别处的用法连起来。

不往知识目录写任何东西。

## 复习页会回到高层

每日复习页（`sb today`、`sb daily`）末尾有“学完以上的卡，回到高层”：今天的卡按支柱分段，每段写这个支柱回答什么、它最新一次整支柱讲解（`sb explain --pillar`）的串起来那句，以及今天这几张卡之间怎样连。今天的卡里有带桥或指针的，会多一行“跨领域”：指出另一个领域里是哪张卡、两边差在哪，或那边只挂指针、讲的就是这张卡；只用指针挂着别的领域概念的支柱，也写出这一点。
