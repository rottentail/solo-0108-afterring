# 余振采样卷

余振采样卷保存机械脉冲试验的原始振动块。采集进程可重试原子批次，复核员能固定观察修订、找出缺块、封存连续前缀，交接可复算的窗口证据，并在长试验结束后按道归档已封存前缀，为下一轮采集腾出空间。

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
| POST `archives` | `track` 与窗口证据原文。证据须成段覆盖 `[0, 已封存)` 中当前归档界线起的至多 512 块，且来源卷、道、样点均相符；缺块、跨卷取证、偏离界线或重复声明返回原因。归档块在现行窗口中显示为已归档。 |
| POST `jobs`、GET `jobs` | 提交 `{"kind":"flush"}` 或 `{"kind":"compact"}` 后以 `job` 查状态。同卷最多一个维护作业。只压实已发布的段。 |
| GET `evidence` | 与窗口输入相同，可用 `expected_seq` 防止读到其他修订，结果可保存为独立 JSON 文件。 |
| POST `verify` | 提交证据原文，复算摘要与覆盖。来源卷标属于交接事实，摘要检验完整性。 |
| GET `status` | 返回现行头、覆盖水位、段和日志、作业和启动恢复记录。 |

HTTP 409 表示所见事实和当前状态冲突，正文给出原因。持久写入得到结果后再回复 HTTP。客户端超时或掉线可按原批号查询回执或提交完全相同的批次。同一归档证据原文重投返回原归档回执。封存前缀持续存在，进程内观察票只能在该次启动期间使用；归档不改变观察票的读取内容。

## 本机验证

```sh
python3 -m compileall -q afterring examples
python3 examples/walkthrough.py
python3 examples/archive.py
python3 examples/overlap.py --rows 8192
```

第一份示例开启多个真实子进程并给出登记、并发重投、缺块封存、观察票、刷段和压实实测记录。另可用 `python3 examples/walkthrough.py --samples /tmp/afterring-new-samples` 将四份独立恢复样本复制到指定的新目录，来源是示例运行产生的临时卷。第二份示例对比窗口、覆盖和证据入口，输出大卷刷段压实的耗时、写入与维护重叠情况，以及重开后采样和回执核对结果。`examples/archive.py` 用两段累计 8,192 块（其中 4,096 块已封存、可按 512 块一段归档）的 64 点样本，穿插补写后缀、维护和进程中断：先归档、再压实并重启，比较段文件字节总量，并在重启后重投同一归档声明核对结论一致。示例工作目录均由程序隔离。独立自动化测试套件延后。

卷中断样本也可使用 `python3 examples/interruption.py /tmp/afterring-new-interruptions` 采集。示例只启动独立子进程，在两个不同的发布时点结束进程，保留两份卷和 JSON 采集侧记录，供离线比较。输出所在目录必须是新的。
