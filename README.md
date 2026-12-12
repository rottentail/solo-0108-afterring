# 余振采样卷

余振采样卷保存机械脉冲试验的原始振动块。采集进程可重试原子批次，复核员能固定观察修订、找出缺块、封存连续前缀，并交接可复算的窗口证据。

## 运行

需要 Python 3.10 以上和支持文件锁、原子替换及目录同步的本机 POSIX 文件系统。浏览器使用原生 HTML、CSS、JavaScript。应用无需安装第三方包。

```sh
python3 -m afterring.server --volume .afterring --port 8798
```

打开服务打印的本机地址，点「载入演示采样」。道 `coil-a` 的 `[0, 12)` 有三段缺块。可以先封存至 2，再从接续采集补块 2，比较固定观察票和现行窗口。刷段、压实以及重启后的状态可在「卷维护」查看。界面使用的数字均为块编号，曲线以每道采样几何解释样点时间。采集道登记后几何固定。

「封存区间领取」把一段已封存的单道区间登记为一份领取记录，并按段下载。记录号可填到另一台浏览器，从「下载并确认续领段」继续；确认只推进续领位置，不改记录，所以已发出的段字节不变。服务重启后记录与续领位置都在卷上，采集端可以继续写未封存后缀、刷段和压实。接收方把各段文件放进自己的目录后离线执行 `python3 -m afterring.receiver 目录 --claim 记录号`，即可确认各段属于同一领取记录、顺序完整、指出缺少的段并识别同区间另一轮领取的替换段；命令退出码 0 表示完整，2 表示需要复核。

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
| POST `handoffs` | `track`、`start`、`end`、可选 `segment_blocks`（1 至 512，默认 512）与可选 `claim`。把已封存区间按段登记成一份领取记录并返回记录原文；区间未封存或仍有缺块时拒绝，单份交接最多 8,192 块、128 段。相同 `claim` 与相同区间重投返回原记录。 |
| GET `handoff` | `claim`，可选 `ticket`。返回记录摘要、每段摘要、已收段号、首个未收段号 `resume_from` 和缺失段。 |
| GET `handoff-segment` | `claim`、`index`。下载该段原文，含领取记录、块修订和样点；单段最多 512 块、正文不超过 256 KiB，已发出的段字节保持稳定。 |
| POST `acknowledgements` | `claim` 与 `received` 段号数组。持久推进续领位置，重复段号幂等。 |
| GET `handoffs` | 可选 `track`，列出当前视图中的领取记录及各自续领位置。 |
| GET `status` | 返回现行头、覆盖水位、段和日志、作业、领取记录数和启动恢复记录。 |

HTTP 409 表示所见事实和当前状态冲突，正文给出原因。持久写入得到结果后再回复 HTTP。客户端超时或掉线可按原批号查询回执或提交完全相同的批次。封存前缀持续存在，进程内观察票只能在该次启动期间使用。

## 本机验证

```sh
python3 -m compileall -q afterring examples
python3 examples/walkthrough.py
python3 examples/overlap.py --rows 4096
python3 examples/handoff.py
```

第一份示例开启多个真实子进程并给出登记、并发重投、缺块封存、观察票、刷段和压实实测记录。另可用 `python3 examples/walkthrough.py --samples /tmp/afterring-new-samples` 将四份独立恢复样本复制到指定的新目录，来源是示例运行产生的临时卷。第二份示例对比窗口、覆盖和证据入口，输出大卷刷段压实的耗时、写入与维护重叠情况，以及重开后采样和回执核对结果。第三份示例以一条道 4,096 个 64 点已封存块验收分段领取：单段 512 块、下载体不超过 256 KiB；两个浏览器依次领取后重启续领，期间采集端写入未封存后缀并刷段、压实；最后在接收方目录离线校验完整交接、缺段和替换段。可以给出新目录保留段文件和报告。示例工作目录均由程序隔离。独立自动化测试套件延后。

卷中断样本也可使用 `python3 examples/interruption.py /tmp/afterring-new-interruptions` 采集。示例只启动独立子进程，在两个不同的发布时点结束进程，保留两份卷和 JSON 采集侧记录，供离线比较。输出所在目录必须是新的。
