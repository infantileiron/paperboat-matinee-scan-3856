# 纸舟童剧场·晨场验票节拍异常分流

纸舟童剧场三班入口值守队按 5 分钟汇总验票端日志，只记录读码时延、重扫和回执时延。原先人工看平均耗时会漏掉局部异常，换入口误触发并常把操作引导问题派给网络维护。本服务交付分入口类别的指引复核、链路复查及联合复演工单。

## 业务流程

1. 08:30 汇总 5 分钟窗口记录，导出 paperboat-matinee-windows.csv。
2. 08:40 确认固定扶栏和移动引导两套布置类型与历史场次。
3. 08:50 用排演历史拟合 LOF，分场次校准当前候核窗口参考值。
5. 09:05 查看 PM-02 的读码与重扫证据，准备回看入口提示牌。
6. 09:08 对 PM-03 复查链路回执并为 PM-05 保留补参考任务。
7. 09:15 按当班工单签发结果，低样本窗口安排补采。
8. 开场前每班只签发四张验票窗口抽查清单：首轮按 LOF 离群程度挑选并逐条写明理由；
   收到误报/真故障回报后，用同布置已核实样本估计真故障概率重排未领名额，
   并为没查过的节拍保留一个探索位；领单占本班名额，并发互斥、重试幂等。

以设备布置类别分层，基于独立演出场次切分拟合与校准样本。中位数和分位距缩放后用 LOF novelty 模式评估新窗口，校准评分尾部分位设门线，再用偏离程度区分读码环节和回执环节。输入为非个人的区间汇总，结果只给值守人员复核。

## 启动

```sh
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19548/healthz
```

示例配置启用模拟数据，适用于 localhost。API 文档位于
`http://127.0.0.1:19548/docs`。Python 必须为 **3.11.2**。
五个服务使用同一套 Compose，FastAPI 和计算 worker 共用 Python 镜像，
NGINX 提供本机 HTTP 入口，PostgreSQL 保存数据版本、计算和签审，Redis 提供 worker 唤醒与登录限流。

| 角色 | 演示账号 | 操作 |
|---|---|---|
| analyst | analyst@demo.local | 上传 CSV，提交异步计算 |
| reviewer | reviewer@demo.local | 查看审计，复核签发或退回 |
| viewer | viewer@demo.local | 查看数据、结果及签发清单 |

密码均为 `Yangfan-demo-2026`。通过 `POST /api/auth/login` 取得 JWT，
其余业务请求设置 `Authorization: Bearer <token>`。
`docker compose exec -T backend python -m scripts.seed_demo` 可重复初始化演示账号和快照。
独立部署时更新 `JWT_SECRET`、`DB_PASSWORD`，并将 `SEED_DEMO` 设为 `false`。

## 接口

| 流程 | 请求 |
|---|---|
| 读取字段与业务说明 | `GET /api/profile` |
| 读取样本版本和记录 | `GET /api/datasets`、`GET /api/datasets/{dataset_id}/rows` |
| 导入版本 | `POST /api/datasets`，请求体 UTF-8 CSV，头 `Content-Type: text/csv` 与 `X-Dataset-Name` |
| 提交计算 | `POST /api/runs`，JSON 为 `{"dataset_id":"…","options":{}}` |
| 轮询实算和查阅交接清单 | `GET /api/runs/{run_id}`、`GET /api/plans/{run_id}` |
| 记录复核 | `POST /api/plans/{run_id}/review`，JSON 为 `{"decision":"approved","note":"已核对明细"}`，退回用 `returned` |
| 导出已签发的工作清单 | `GET /api/plans/{run_id}/export` |
| 签发/查阅班次抽查清单 | `POST /api/checklists`（`{"run_id":"…","shift":"matinee","capacity":4}`）、`GET /api/checklists/{id}`；等价入口 `POST/GET /api/plans/{run_id}/checklist`、`/api/runs/{run_id}/checklist` |
| 值守领单 | `POST /api/checklists/{id}/claims`，体如 `{"case_id":"PM-02","idempotency_key":"…"}`；省略 `case_id` 时按清单优先级派下一个未领窗口。也接受 `Idempotency-Key` 头与 `/claim`、`/assign` 别名 |
| 登记核验回报 | `POST /api/checklists/{id}/reports`，体如 `{"case_id":"PM-02","outcome":"true_fault","note":"…"}`；`outcome` 亦接受 `false_alarm` 与中文「真故障/误报」、`result/verdict` 等别名，路径另有 `/feedback`、`/report`、`/verifications` |
| 按最新回报重排 | `POST /api/checklists/{id}/replan`（别名 `/refresh`） |
| 导出抽查清单 CSV | `GET /api/checklists/{id}/export`（含位置、入选方式、中文理由、概率、领单人与回报） |

抽查清单对所有登录角色开放（值守组任一账号均可领单/回报）。每个 `(run_id, shift)`
只有一张清单，`capacity` 默认且业务上为 4；重复签发同一班次返回原清单。

### 抽查清单的挑选与名额规则

1. **首轮按离群程度**：清单取该 run 候核窗口（`items`）中 `lof_score` 最低
   （越负越离群）的前 4 个，同分按 `case_id` 兜底；无 LOF 分的低样本/缺布置
   窗口垫后并在理由中说明补采或补参考。每条 `entries[].reason` 都写明得分、
   校准门线、离群名次、维度偏移与分流动作。
2. **回报后的同布置校准**：按 `setup` 汇总本班已核实回报的真故障/误报数，
   用 Beta(1,1) 拉普拉斯平滑得到 `p=(k+1)/(n+2)`（零样本为 0.5，回落到
   离群排序）。未领名额按「同布置故障概率降序 → LOF 离群升序」补选，
   理由引用样本数与概率。
3. **未查节拍探索名额**：只要还有本班既未领单也无回报的候选，4 个名额中
   固定保留 1 个 `pick="explore"`，选其中离群最强者，保证覆盖校准样本未
   触达的节拍。
4. **已领锁定、晚到回报只影响未领选择**：领单即占用本班名额，重排时已领
   条目原样保留（理由与 `pick` 不变，响应中带 `claim`）；回报驱动的重排
   只重算其余位置。
5. **并发与幂等**：领单事务先对清单行 `SELECT … FOR UPDATE` 串行化，再做
   名额计数与占用检查，数据库另有 `(roster_id, case_id)` 与
   `(roster_id, idempotency_key)` 唯一约束。两人同时领同一窗口至多一人
   成功（另一人 409）；同幂等键重试（或同一人对同一窗口的无键重试）返回
   原领单，`quota.claimed` 不重复增加；名额满后新领单返回 409。

`backend/tests/` 下有不依赖数据库的策略测试（`test_roster_engine.py`）与
基于 PostgreSQL + TestClient 的 API/并发测试（`test_checklist_api.py`）。
在 `backend/` 下设置 `DATABASE_URL` 等环境变量后执行
`python -m pytest tests/ -q` 即可；数据库不可用时集成测试自动跳过。

数据导入按内容哈希去重。CSV 须包含下列字段和唯一的 `case_id`。
`cohort` 接受 `history`（参考或训练）和 `candidate`（待计算）。

| 字段 | 类型 |
|---|---|
| `setup` | category |
| `performance` | category |
| `scan_count` | number |
| `camera_p90_ms` | number |
| `ack_p90_ms` | number |
| `retry_count` | number |

## 模型参数

- `tail_fraction` 独立校准尾部分位 0.03 至 0.25，默认 0.08
- `min_scans` 每候核窗口最少 8 至 40 笔，默认 12

计算状态为 `queued`、`running`、`succeeded`、`failed`。
计算失败通过 run 的 `error` 返回，修正输入后可提交新 run。
种子由 `backend/src/business/demo.py` 生成，模型拟合与业务分流位于 `backend/src/business/`。
底层 API、存储和签审在 `backend/src/`，镜像启动与演示数据初始化位于 `backend/`。
本地开发可在 `backend/` 下安装 `requirements.txt`，设置 Compose 中的四个连接及认证变量并运行
`uvicorn src.main:app` 和 `python -m src.worker`。

停止栈用 `docker compose down`。项目采用 [MIT](LICENSE)。
