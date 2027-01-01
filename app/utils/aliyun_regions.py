# app/utils/aliyun_regions.py
"""阿里云地域数据：启动初始化 + 静态兜底 + 运行期懒升级。

背景：地域缓存原先仅启动时用 en_name='main' 账号填充（公司遗留约定），
新初始化数据库无账号时地域接口永远返回空数组。现改为：
- 启动时有 aliyun 账号 → 实时拉取；无账号或拉取失败 → 内置静态兜底数据
- 接口读取时若当前为兜底数据且已有 aliyun 账号 → 按冷却间隔尝试实时升级，
  运行期新建账号后无需重启服务

静态兜底数据（app/data/aliyun_regions_fallback.json）为阿里云公开地域
元数据（DescribeRegions 原始结构：RegionId / RegionEndpoint / LocalName），
2026-11-25 自实时接口快照固化，随仓库分发；地域列表变动极少，过期风险低。
"""
import asyncio
import json
import time
from pathlib import Path

from settings import Settings

FALLBACK_FILE = Path(__file__).resolve().parent.parent / "data" / "aliyun_regions_fallback.json"
# 兜底态下尝试实时升级的最小间隔（秒）：避免坏凭证时每个请求都打云 API
UPGRADE_COOLDOWN = Settings().aliyun_regions_upgrade_cooldown_seconds


def _load_fallback():
    try:
        return json.loads(FALLBACK_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def _fetch_live(app):
    """取第一个 aliyun 账号实时拉取地域；无账号或失败返回 None（不抛异常）。"""
    from app.dao.cloud_account_dao import CloudAccountDAO
    from cloudinstancehandler.aliyun.ECS import ECS

    with app.app_context():
        accounts, _ = CloudAccountDAO.list_accounts(cloud_provider="aliyun", page=1, per_page=1)
        if not accounts:
            return None
        account = accounts[0]
        try:
            ecs = ECS(access_key=account.ak, secret_key=account.sk)
            regions = asyncio.run(ecs.fetch_regions_async())
            if regions:
                app.config["Aliyun_Regions_Last_Live_Account"] = account.en_name
                return regions
        except Exception as e:
            app.logger.warning(
                "Aliyun regions live fetch failed (account=%s): %s", account.en_name, e
            )
    return None


def init_aliyun_regions(app):
    """启动时调用（create_app）：实时优先，无账号/失败用静态兜底，保证缓存永不为空。"""
    regions = _fetch_live(app)
    if regions:
        app.config["Aliyun_Regions"] = regions
        app.config["Aliyun_Regions_Source"] = "live"
        print(f" * App Bootstrap: Aliyun regions initialized ({len(regions)} regions, live, "
              f"account={app.config.get('Aliyun_Regions_Last_Live_Account')})")
    else:
        fallback = _load_fallback()
        app.config["Aliyun_Regions"] = fallback
        app.config["Aliyun_Regions_Source"] = "fallback"
        print(f" * App Bootstrap: Aliyun regions using static fallback ({len(fallback)} regions)")


def read_aliyun_regions(app):
    """接口读取入口：兜底态且已有账号时按冷却尝试实时升级（运行期建账号免重启）。"""
    if app.config.get("Aliyun_Regions_Source") == "fallback":
        now = time.monotonic()
        last = app.config.get("Aliyun_Regions_Last_Attempt", 0)
        if now - last >= UPGRADE_COOLDOWN:
            app.config["Aliyun_Regions_Last_Attempt"] = now
            regions = _fetch_live(app)
            if regions:
                app.config["Aliyun_Regions"] = regions
                app.config["Aliyun_Regions_Source"] = "live"
                app.logger.info(
                    "Aliyun regions upgraded from fallback to live (%s regions)", len(regions)
                )
    return app.config.get("Aliyun_Regions", [])
