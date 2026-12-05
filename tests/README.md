# 测试体系说明

结构参照 `../../CloudInstanceHandler/tests`（三层策略），按 Flask 应用形态适配。

## 三层策略（投入产出比递减，按序推进）

| 层 | 位置 | 内容 | 依赖 |
|---|---|---|---|
| 1. 纯逻辑层 | `tests/unit/`（规划） | utils 纯函数：hosts_parser / ping_util / dns_util / funcs / crypto / transaction，无需 Flask 上下文 | 零 mock、零网络 |
| 2. 接口层 | `tests/test_*.py` | `create_app` + `test_client` 冒烟：启动流程、蓝图注册、响应外壳、鉴权、各模块接口 | SQLite 临时库（conftest 自动隔离） |
| 3. 集成层 | `tests/integration/`（规划） | 真实云 API / 外部环境调用，`@pytest.mark.integration` 标记 | 真实凭证（环境变量注入），缺失自动 skip |

## 隔离约定（重要）

- **严禁连接生产**：本仓库为生产副本，测试中不得出现生产 MySQL、OP 老库（172.30.x.x）、真实云 AK/SK。
- `conftest.py` 在 `create_app` 前用 `monkeypatch.setenv` 注入 env（`DB_BACKEND=sqlite`、`DATA_DIR` / `LOG_DIR` / `DOWNLOAD_DIR` 指向 pytest 临时路径、测试专用密钥）：配置读取优先级为 env > `.env`，因此每个测试都是独立 SQLite 临时库，不触碰 `database/`、`log/`、`download/` 真实目录，本机 `.env` 取值也不会渗入。
- 测试用户经 `make_user` / `admin_headers` / `user_headers` fixture 显式创建，不依赖 `create_app` 引导的随机 admin 密码。
- `create_app` 在存在 `en_name='main'` 阿里云账号时会真实调用云 API；临时库为空，不会触发（新增测试数据时注意勿造出该账号）。

## 运行

```bash
# 使用工作区共享 venv（系统 python3 无依赖）
cd intetool-backend
~/workspace/.venv/bin/python -m pytest                        # 全部（集成层无凭证自动 skip）
~/workspace/.venv/bin/python -m pytest -m "not integration"   # 仅纯逻辑 + 接口层
```

## 当前覆盖

- `test_app_factory.py`：预期路由/蓝图注册、已删模块（`main`/`log_viewer`）不复活哨兵、admin 引导、`/health`
- `test_response_envelope.py`：统一响应外壳字段、`X-Trace-ID` 透传、404 错误码
- `test_auth.py`：登录成功/失败/非 JSON 请求(415)/空 JSON body(400)、`/api/me` 鉴权（缺失/无效 Token）、敏感字段不回显、`@require_role` 角色拦截与 admin 放行（201）
- `test_cid_contract.py`：CID 接口签名契约哨兵（inspect.signature 静态绑定，不调云 API；CID 改签名这里先红）
- `test_time_format.py`：时间契约（+00:00 ISO 输出、naive UTC 入库）
- `test_task_runner.py`：后台任务基建（app context 注入、去重与释放、on_crash 兜底、崩溃恢复标记）
- `test_cid_data_service.py`：CID 归一化纯逻辑（判空陷阱 / ID float64 退化 / 列漂移缺键 / tags 双风格 / 时间多形态），tests/unit 层首批用例
- `test_cloud_resource.py`：云资产清单模块冒烟——monkeypatch CID 适配层后走真实任务线程 + 临时 SQLite 全链路（同步成功/partial/假 0 failed/gone 软删/取消/重复提交 409/角色与鉴权）
- `test_alarm_rule.py`：告警规则模块冒烟——同上模式（delete-and-replace 整替语义/scope 计数/0 规则与 PARSE_ERROR warning/取消/409/角色与鉴权）
- `test_alarm_scan.py`：告警扫描 L4 判定语义全用例——直接播种资产/规则/关联构造数据（零 CID 调用），覆盖 INSTANCE 排除、ALL 覆盖（映射命中/未知 namespace 保守/policy_regions 地域限定）、TAG/GROUP 疑似覆盖、PARSE_ERROR 不覆盖、白名单通配、profile 各类过滤、require_rule_enabled、scope 三模式、统计口径守恒、profile/映射表 CRUD 与权限、Excel 导出（双工作表/筛选/409/404/鉴权）
- `integration/test_cloud_resource_aliyun.py`：真实阿里云资产同步冒烟（需 ALIYUN_ACCESS_KEY/SECRET_KEY 环境变量，缺失自动 skip；断言只用计数与状态，不落盘真实资源数据）
- `integration/test_alarm_rule_aliyun.py`：真实阿里云 CMS 规则同步冒烟（同上约定；0 规则合法但必须带权限提示 warning）
- `integration/test_alarm_scan_aliyun.py`：真实阿里云扫描全链路（资产同步→规则同步→扫描），断言统计口径守恒与 findings 行数一致

待补计划见 TODO.md（本地文件，不入仓库）。
