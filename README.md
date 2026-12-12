# 余振采样卷

余振采样卷保存机械脉冲试验的原始振动块。采集进程可重试原子批次，复核员能固定观察修订、找出缺块、封存连续前缀，并交接可复算的窗口证据。

## 运行

需要 Python 3.10 以上和支持文件锁、原子替换及目录同步的本机 POSIX 文件系统。浏览器使用原生 HTML、CSS、JavaScript。应用无需安装第三方包。

```sh
python3 -m afterring.server --volume .afterring --port 8798
```

打开服务打印的本机地址，点「载入演示采样」。道 `coil-a` 的 `[0, 12)` 有三段缺块。可以先封存至 2，再从接续采集补块 2，比较固定观察票和现行窗口。刷段、压实以及重启后的状态可在「卷维护」查看。界面使用的数字均为块编号，曲线以每道采样几何解释样点时间。采集道登记后几何固定。

## HTTP 工作面

所有数据接口位于 `/afterring/v1/`，请求和响应使用 JSON。各示例均在独立临时卷运行。`expected` 在提交块时为当前可见块修订，0 对应缺块。封存时它表示当前排他的封存终点。`null` 样点用于撤回有效块。

| 方法和入口 | 输入与效果 |
| --- | --- |
| POST `tracks` | `track`、`origin_us`、`period_us`、`width`。返回已登记几何和提交修订。 |
| GET `tracks` | 可选 `ticket`，列出视图中可见的采集道。 |
| POST `batches` | `batch` 与 `blocks`。块填 `track`、`index`、`expected`、`samples`，一批可跨道。 |
| GET `receipts` | `batch`、可选 `ticket`。查询已完整提交的批次。 |
| GET `window`、`coverage` | `track`、`start`、`end`、可选 `ticket`，最多 512 块。前者包含样点，后者只返回覆盖信息。 |
| POST `observations` | 空对象领取观察票，有 `release` 字段时释放对应票。最多同时持有 12 张，重启后需重领。 |
| POST `seals` | `track`、`end`、`expected`。每次至多推进 512 块。缺块时返回确切区间。 |
| POST `jobs`、GET `jobs` | 提交 `{"kind":"flush"}` 或 `{"kind":"compact"}` 后以 `job` 查状态。同卷最多一个维护作业。只压实已发布的段。 |
| GET `evidence` | 与窗口输入相同，可用 `expected_seq` 防止读到其他修订，结果可保存为独立 JSON 文件。 |
| POST `verify` | 提交证据原文，复算摘要与覆盖。来源卷标属于交接事实，摘要检验完整性。 |
| POST `resupply` | 只读补投安排。`batches` 每项给 `batch`、原样 `blocks`，可选 `depends_on`。可带 `ticket` 或 `expected_seq` 固定观察窗口。 |
| GET `status` | 返回现行头、覆盖水位、段和日志、作业和启动恢复记录。 |

补投安排只读：每次核对都返回同一观察窗口下的完整结论，`summary` 给出各状态批数，`replay` 按依赖顺序列出可照原样重投的批，`batches` 逐批给出 `status`（`confirmed`、`ready`、`waiting`、`blocked`、`redo`）、`cause`、以及每条判断来自哪份回执、哪个块或哪条依赖前批的 `evidence`。`redo` 表示需值班员重做，常见原因有原回执内容不符、块前置修订已变或封存、清单同号异文、同批内两块互抢同一块。`blocked` 批给出 `stopped_after`，指向阻断它的前批。

HTTP 409 表示所见事实和当前状态冲突，正文给出原因。持久写入得到结果后再回复 HTTP。客户端超时或掉线可按原批号查询回执或提交完全相同的批次。封存前缀持续存在，进程内观察票只能在该次启动期间使用。

## 本机验证

```sh
python3 -m compileall -q afterring examples
python3 examples/walkthrough.py
python3 examples/resupply.py
python3 examples/overlap.py --rows 4096
```

第一份示例开启多个真实子进程并给出登记、并发重投、缺块封存、观察票、刷段和压实实测记录。另可用 `python3 examples/walkthrough.py --samples /tmp/afterring-new-samples` 将四份独立恢复样本复制到指定的新目录，来源是示例运行产生的临时卷。补投示例复现两盒断线、甲盒块改写、前批缺失、跨道 16 批同号异文、改写与刷段穿插以及固定窗口重算，并核对全程不新增采样回执。第二份示例对比窗口、覆盖和证据入口，输出大卷刷段压实的耗时、写入与维护重叠情况，以及重开后采样和回执核对结果。示例工作目录均由程序隔离。独立自动化测试套件延后。

卷中断样本也可使用 `python3 examples/interruption.py /tmp/afterring-new-interruptions` 采集。示例只启动独立子进程，在两个不同的发布时点结束进程，保留两份卷和 JSON 采集侧记录，供离线比较。输出所在目录必须是新的。
