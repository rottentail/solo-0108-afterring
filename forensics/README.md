# 外审余振取证包（离线）

本包用于外审离线复算，**不需要启动采集服务、不依赖网络或第三方包**。所有证据原件均由真实
`afterring` 采集服务通过 `GET /afterring/v1/evidence` 导出，并在落盘前经同一服务
`POST /verify` 复算通过；构建脚本只保存与登记，不手写任何样点。

## 审计单（来自 `package-manifest.json -> audit_order`）

| 项 | 值 |
| --- | --- |
| 指定卷 | 见 `audit_order.volume`（32 位卷标） |
| 采集道 | `coil-a` |
| 采样几何 | 原点 `1000000us`、样点间隔 `250us`、每块 `4` 样点 |
| 交班窗口 | 块 `[0,12)`（半开），即样点时间 `[1000000, 1012000) us` |
| 指定修订 | 交班观察票固定的 `handoff_seq`（撤回第二段之后的修订） |

窗口三段：第一段 `[0,4)`、第二段 `[4,8)`、第三段 `[8,12)`。

## 证据原件（`evidence/`）

| 文件 | 来源卷/修订 | 覆盖窗口 | 事实 | 外审可否引用 |
| --- | --- | --- | --- | --- |
| `field/E1-handoff-observation.json` | 指定卷 seq=handoff_seq | `[0,8)` | 第一段实采全零块并封存；第二段在指定修订明确缺块（撤回） | 第一段可引用 |
| `field/E2-stale-current-export.json` | 指定卷 seq=handoff_seq-1 | `[0,8)` | 撤回后仍用撤回前旧观察票从现行卷导出，显示第二段有采样；原件自洽但修订已被取代 | 不可引用（冲突旧观察） |
| `field/E3-sibling-volume.json` | 同名异源卷 | `[0,12)` 内仅第三段在场 | 道名同为 `coil-a`，但卷标不同、原点 `2500000us`/宽 8 与审计单不符 | 不可引用（非同一观察的可信出处） |
| `follow-up/E4-seg3-backfill.json` | 指定卷 seq>handoff_seq | `[0,12)` | 漏导后补，固定观察票导出并立即释放；第二段仍缺 | 补入后第三段可引用 |

每个原件在清单中登记了两个摘要：`sha256`（服务端证据信封内窗口摘要，复算用）与
`file_sha256`（整文件传输摘要，交换/删除/篡改检测用）。

## 离线复算入口（接手人）

```sh
python3 -I forensics/tools/offline_recompute.py forensics \
        --json forensics/recompute/result.json
```

- 纯标准库；`-I` 隔离模式，不读取工作目录中的任何可植入模块。
- 逐原件独立复算 `afterring-evidence/1` 的窗口摘要与覆盖声明（规则与服务端
  `afterring/verify.py` 一致），再按审计单裁决每个块区间。
- 引用不到的区间区分两类：
  - `missing_content`：指定修订明确缺块（撤回等事实有同卷原件明示，第二段属此）。
  - `missing_source`：指定修订缺证，没有同一观察的可信出处（异卷/异原点原件不可采信，
    补证前的第三段属此）。
- 输出同时给出块区间与换算后的样点时间区间（微秒，半开）。
- 工具只读取证据，**绝不把取证包登记或写入为新的采集卷**。

## 一键演练（可选，全部在临时副本上进行）

```sh
python3 -I forensics/tools/tamper_demo.py
```

依次演示：交班修订（仅第一段可引用）→ 补入第三段证据（可引用范围扩展到第三段，第二段仍缺）
→ 在一次性副本上交换两个原件、删除原件、篡改样点。后三种情况都会按发生的事实缩小可引用
范围并在 `integrity_events` 中点名对应原件；交付原件本身不会被改动。

## 重新构建（需要本机采集服务）

```sh
python3 -I forensics/tools/build_package.py --stage handoff   # 只到交班修订
python3 -I forensics/tools/build_package.py                   # 含第三段补证
```

构建会在临时目录启动两个隔离的真实卷服务（现行卷、同名异源卷），结束后把卷目录复制到
`volumes/` 仅作溯源；离线复算不读取 `volumes/`。观察票是进程内句柄、不跨进程，离线以
「卷标 + seq」指认修订。

## 目录

```
forensics/
├── README.md
├── package-manifest.json      # 审计单、采集时间线、原件登记与双摘要
├── evidence/
│   ├── field/                 # 现场导出的三份原件（各只覆盖部分窗口）
│   └── follow-up/             # 第三段漏导补证原件
├── tools/                     # 构建、离线复算、演练脚本（纯标准库）
├── volumes/                   # 两个真实卷的溯源副本（离线复算不依赖）
└── recompute/                 # 复算报告与一次性篡改副本（生成物）
```
