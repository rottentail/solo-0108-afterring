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
| GET `evidence_stream` | 输入同上，单窗最多 4096 块，返回 `afterring-evidence/2` 分帧二进制证据（`.are2`），适合边收边校验的长固定窗口。 |
| POST `verify` | 提交 `afterring-evidence/1` 证据原文，复算摘要与覆盖。来源卷标属于交接事实，摘要检验完整性。 |
| POST `verify_stream` | 提交 `afterring-evidence/2` 二进制原文（`application/octet-stream`，最多 4 MiB），逐帧复算 CRC32、链式 SHA-256 与覆盖声明。 |
| GET `status` | 返回现行头、覆盖水位、段和日志、作业和启动恢复记录。 |

HTTP 409 表示所见事实和当前状态冲突，正文给出原因。持久写入得到结果后再回复 HTTP。客户端超时或掉线可按原批号查询回执或提交完全相同的批次。封存前缀持续存在，进程内观察票只能在该次启动期间使用。

## 本机验证

```sh
python3 -m compileall -q afterring examples
python3 examples/walkthrough.py
python3 examples/overlap.py --rows 4096
python3 examples/stream_evidence.py
```

第一份示例开启多个真实子进程并给出登记、并发重投、缺块封存、观察票、刷段和压实实测记录。另可用 `python3 examples/walkthrough.py --samples /tmp/afterring-new-samples` 将四份独立恢复样本复制到指定的新目录，来源是示例运行产生的临时卷。第二份示例对比窗口、覆盖和证据入口，输出大卷刷段压实的耗时、写入与维护重叠情况，以及重开后采样和回执核对结果。第三份示例用现版服务实际导出的两种证据做兼容对照，并以 4096 个 64 点块构造跨分界缺口、重复块帧和采样中途截断输入，最后用 tracemalloc 实测流式校验新增峰值内存不超过 2 MiB。示例工作目录均由程序隔离。独立自动化测试套件延后。

### 证据格式迁移

旧台继续使用 `afterring-evidence/1`（`GET evidence` / `POST verify` 的 JSON 信封与整体 SHA-256），升级后的入口对历史存档给出完全相同的复算结果。新台使用 `afterring-evidence/2`：一个头帧（来源卷标、视图修订、几何、窗口与封存界线）、按块号升序排列的块帧（每帧自带长度和 CRC32，样点为有符号 16 位整数）和一个尾帧（块数、覆盖声明与覆盖全部块帧原文的链式 SHA-256）。接收端可用 `afterring.streaming.StreamVerifier` 按任意字节分片 `feed()`，随时读取 `progress()` 已校验进度；链路在采样中途截断时不会给出结论，只有整窗收齐且全部复算通过后 `finish()` 才返回与 v1 同构的交接结论。校验状态仅保留挂起帧字节、一张覆盖位图和哈希上下文，额外内存与窗口块数无关。

卷中断样本也可使用 `python3 examples/interruption.py /tmp/afterring-new-interruptions` 采集。示例只启动独立子进程，在两个不同的发布时点结束进程，保留两份卷和 JSON 采集侧记录，供离线比较。输出所在目录必须是新的。
