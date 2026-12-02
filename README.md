# 二手布面家具清洁耗量配给

南樟社区循环中心三人家具翻新工位的纯后端工作流。每张布面椅或软垫登记面积、吸水性、前次测试残痕及污染评分。固定一杯用量常造成小垫剩液、大椅中途取液，工作台没有分次领用记录。向配料岗交接每件预估水基清洁液用量和补给优先级，按量杯刻度与当班可领毫升数分配。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18309/healthz
curl --fail http://127.0.0.1:18309/api/workflow
```

直接访问 API 使用端口 19309，通过网关使用 18309，PostgreSQL 映射至 17809。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `nanzhang-upholstery-fluid-F11.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-furniture-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/upholstery-cleaning-logs` 定位 `nanzhang-upholstery-fluid-F11.csv`。自有批次通过 `POST /api/upholstery-cleaning-logs` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 Gamma 广义线性回归 指标 `holdout_gamma_deviance`。门槛为 ≤ 0.065，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18309/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-furniture-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/upholstery-station-allocation?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

### 配料间交接

用 `nanzhang-upholstery-fluid-F11.csv` 将以往软垫和布面椅的实测用量与本周等待工单合并录入。输入面积、吸水百分比、污渍等级及是否需要二次测试。训练部分至少有 30 个严格正值，候排工单用量填零。队龄和布类用于配给汇总。

Gamma 回归使用对数链接函数和面积的 `log1p` 变换，固定切分留出四分之一历史，按 Gamma 偏差及毫升绝对误差评估。试洗整杯用光仍未洗净的椅子只记耗量下限：这类历史行把 `used_ml` 填成实际用光的杯量并置 `censored=1`（仍须 `observed=1`），拟合时以右删失形式进入 Gamma 似然，只记下限、与精确实测一起估计同一个均值。

每种布类从候选倍率 `portion_multipliers` 中挑最小的达标档：该档把留出集中本布类精确实测椅的至少 `coverage_target`（默认 90%）盖在整杯配额内。估量乘该倍率后向上凑整到 25 mL 杯。没有布类专属留出时退回全局档；没有任何候选档达到覆盖率的布类进入小块试用队列。晚到补录的实测行用参数 `late_record_ids` 强制并入下一次留出，让原档在新数据上重判。`reserve_quantile` 仅作为旧的单倍率模式保留。

配料包含现成的水基液体耗量与领用台账。排程优先较早进件，整杯配给。`capacity` 的每单位代表 25 mL 刻度；容量 5 即 125 mL。`GET` 为无状态预览；`PUT` 同一路径推进持久台账，`confirmed` 按列表顺序（即确认顺序）生效。晚到记录让原档失效时，未开洗的旧单停领、已开洗的按开工时杯数领完；余液先补欠量再发新单。`GET .../chairs/{chair_id}` 按椅回读还能领几杯及依据。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `fabric` | 类别字符串 |
| `area_m2` | 0.05–25 |
| `absorbency_pct` | 0–100 |
| `soil_grade` | 1–5 |
| `retest_needed` | 0–1 |
| `queue_hours` | 0–72 |
| `used_ml` | 0–8000 |
| `observed` | 0–1 |
| `censored` | 0–1（默认 0，仅历史行可置 1） |

调优字段为 `portion_multipliers`、`coverage_target`，并可选 `late_record_ids`；`reserve_quantile` 为兼容保留。可查阅 `backend/src/domain/algorithm.py` 与 `ledger.py` 中的拟合、指标、导出字段和台账状态机。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发使用 Python 3.11.2，容器构建时验证补丁版本。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
