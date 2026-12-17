#!/usr/bin/env python3
"""
Local intelligent stock selector.

It intentionally prefers "no recommendation" over weak signals. The model is a
decision-support tool, not a guarantee of profit.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import functools
import hashlib
import http.server
import json
import math
import os
import pathlib
import re
import socketserver
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import requests
import exchange_calendars as xcals

import history_evaluation
import model_observation_ledger
import observation_outcome_ledger
import production_rule_model
import return_opportunity
import sector_metadata
import security_identity
import opportunity_outcome_ledger
import rule_outcome_ledger

try:
    import historical_replay
except ImportError:  # Retrospective replay is an isolated optional research artifact.
    historical_replay = None

try:
    import ten_day_model
except ImportError:  # The selector must still publish an explicit fail-closed card.
    ten_day_model = None

try:
    import event_pipeline
except ImportError:  # Official-event evidence is optional at import time, never at the decision gate.
    event_pipeline = None

try:
    import ten_day_rank_model
except ImportError:  # The parallel excess-return model must fail closed while it is collecting data.
    ten_day_rank_model = None

try:
    import rank_sample_pipeline
except ImportError:  # Point-in-time rank samples are optional only at import time.
    rank_sample_pipeline = None

from market_calendar import (
    CALENDAR_VERSION,
    calendar_id,
    expected_quote_session,
    market_trade_windows,
    quote_session_phase,
    session_dates,
    session_close_at,
    session_open_at,
)


ROOT = pathlib.Path(__file__).resolve().parent
STATIC = ROOT / "static"
CACHE = ROOT / "data"
PICKS = CACHE / "picks"
OUTCOMES = CACHE / "outcomes"
EXECUTABLE_OUTCOMES = OUTCOMES / "executable"
A_SHARE_KLINE_CACHE = CACHE / "runtime-cache" / "a_share_daily.json"
DYNAMIC_MARKET_CACHE = CACHE / "runtime-cache" / "hk_us_dynamic_recall.json"
HK_US_KLINE_CACHE = CACHE / "runtime-cache" / "hk_us_daily.json"
MARKET_RECALL_EXPANSION_PATH = CACHE / "universes" / "market_recall_expansion_v2.json"
HISTORICAL_REPLAY_ARTIFACT_PATH = CACHE / "backtests" / "archived-shortlist-replay-v1.json"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
CN_TZ = ZoneInfo("Asia/Shanghai")
MODEL_VERSION = "smart-selector-2026-08-29.1-two-tier-rule"
FORECAST_TRADE_DAYS = 10
FORECAST_LABEL = "未来2周"
TEN_DAY_LABEL_VERSION = "r10-net-total-return-v1"
SHADOW_TEN_DAY_MODEL_ID = "ten-day-rule-shadow-v1"
SHADOW_TEN_DAY_LABEL_VERSION = "shadow-net-return-10-session-v1"
HORIZON_RANGE_METHOD_ID = "realized-vol-drift-shadow-v1"
HORIZON_RANGE_CONTRACT_VERSION = "horizon-range-v1"
SERENITY_SKILL_DIR = pathlib.Path.home() / ".agents" / "skills" / "serenity-skill"
SCHEMA_VERSION = "selector-snapshot-v2"
SELECTOR_MODE = "legacy_active_v2_dual_low_shadow"
V2_WEIGHTS_VERSION = "v2-rule-prior-1"
UNIVERSE_VERSION = "recall-v2-5-dynamic-hk-us"
DUAL_LOW_MODEL_ID = "dsa-screening-score-v1"
DUAL_LOW_PACKAGE_VERSION = "1.0.0"
DUAL_LOW_STRATEGY_ID = "dual_low"
DUAL_LOW_POOL_SCOPE = "a_share.merged_recall_quote_pool.pre_kline_v1"
DUAL_LOW_BRIDGE = ROOT / "scripts" / "score_dual_low.mjs"
DUAL_LOW_FACTOR_KEYS = ("value", "stability", "liquidity", "momentum", "activity", "reversal", "size")
MODEL_KLINE_HISTORY_LIMIT = 260
# 220 bars are the minimum needed for 100 train dates, two 10-date
# embargoes, 30 calibration dates, 40 test dates, 20 feature lookback bars and
# the 10-session label horizon.  A shorter current cache must be refreshed.
MODEL_KLINE_MIN_HISTORY = 220
A_SHARE_KLINE_CACHE_VERSION = "a-share-daily-kline-v2"
A_SHARE_KLINE_ADJUSTMENT_POLICY = "qfq-forward-adjusted-v1"
HK_US_KLINE_CACHE_VERSION = "hk-us-daily-kline-v2"
TEN_DAY_SHADOW_MODEL_ID = "ten-day-technical-shadow-v1"
TEN_DAY_SHADOW_FEATURE_SCHEMA = "technical-d1-v1"
NETWORK_RETRY_ATTEMPTS = 3
NETWORK_RETRY_BASE_DELAY_SECONDS = 0.25
NETWORK_RETRY_MAX_DELAY_SECONDS = 1.0
A_SHARE_RECALL_TARGET = 300
HK_RECALL_TARGET = 200
US_RECALL_TARGET = 300
DYNAMIC_MARKET_RECALL_POLICY_VERSION = "hk-us-cross-section-v2-hk-intraday-audited"
DYNAMIC_MARKET_ROUTE_TARGETS = {
    "hk": {"momentum": 45, "pullback": 35, "activity": 35, "quality": 30, "liquidity": 55},
    "us": {"momentum": 70, "pullback": 50, "activity": 45, "quality": 45, "liquidity": 90},
}
DYNAMIC_MARKET_MIN_ELIGIBLE = {"hk": 210, "us": 315}
DYNAMIC_MARKET_MIN_SCORE_COVERAGE = 0.98
DYNAMIC_MARKET_MAX_REGULAR_SOURCE_AGE = dt.timedelta(minutes=45)
DYNAMIC_MARKET_MAX_SOURCE_FUTURE_SKEW = dt.timedelta(minutes=5)
HK_INTRADAY_LIQUIDITY_POLICY_VERSION = "hk-intraday-scaled-amount-v1"
HK_STANDARD_MIN_AMOUNT_HKD = 20_000_000
HK_INTRADAY_MIN_AMOUNT_HKD = 2_000_000
HK_INTRADAY_MIN_MARKET_CAP_HKD = 1_000_000_000
HK_ADAPTIVE_LIQUIDITY_MAX_PAGE = 6
EASTMONEY_DELAYED_URL = "https://push2delay.eastmoney.com/api/qt/clist/get"
EASTMONEY_BACKUP_URL = "https://push2.eastmoney.com/api/qt/clist/get"
EASTMONEY_HK_BACKUP_URL = EASTMONEY_BACKUP_URL
EASTMONEY_DISCOVERY_SECONDS = 75
DYNAMIC_MARKET_ORIGIN = "dynamic_market_snapshot"
DYNAMIC_MARKET_CACHE_ORIGIN = "dynamic_market_snapshot_cache"
A_SHARE_BOARD_TARGETS = {
    "sh_main": 90,
    "sz_main": 75,
    "chinext": 75,
    "star": 60,
}
A_SHARE_ROUTE_TARGETS = {
    "event": 40,
    "momentum": 80,
    "pullback": 65,
    "liquidity": 85,
    "history": 30,
}
A_SHARE_BOARD_ROUTE_TARGETS = {
    "sh_main": {"event": 12, "momentum": 24, "pullback": 20, "liquidity": 25, "history": 9},
    "sz_main": {"event": 10, "momentum": 20, "pullback": 16, "liquidity": 21, "history": 8},
    "chinext": {"event": 10, "momentum": 20, "pullback": 16, "liquidity": 21, "history": 8},
    "star": {"event": 8, "momentum": 16, "pullback": 13, "liquidity": 18, "history": 5},
}
A_SHARE_MIN_BROAD_POOL_COUNT = 240
A_SHARE_MIN_QUOTE_COVERAGE = 0.98
A_SHARE_DEEP_SCORE_LIMIT = 300
A_SHARE_MIN_TECHNICAL_SCORE_COVERAGE = 0.98
A_SHARE_MIN_DEEP_SCORE_COVERAGE = 0.98
A_SHARE_POOL_HEALTH_CONTRACT_VERSION = "a-share-pool-health-v2"
YAHOO_QUOTE_FRESHNESS_POLICY = "latest_exchange_session_v1"
MARKET_SOURCE_TIMEZONES = {
    "a_share": ZoneInfo("Asia/Shanghai"),
    "hk": ZoneInfo("Asia/Hong_Kong"),
    "us": ZoneInfo("America/New_York"),
}

V2_REGIME_WEIGHTS = {
    "trend_risk_on": {
        "event": 0.20,
        "technical": 0.30,
        "industry": 0.20,
        "liquidity_flow": 0.20,
        "quality": 0.10,
    },
    "range": {
        "event": 0.25,
        "technical": 0.20,
        "industry": 0.15,
        "liquidity_flow": 0.20,
        "quality": 0.20,
    },
    "risk_off": {
        "event": 0.15,
        "technical": 0.15,
        "industry": 0.10,
        "liquidity_flow": 0.30,
        "quality": 0.30,
    },
    "high_vol": {
        "event": 0.30,
        "technical": 0.15,
        "industry": 0.10,
        "liquidity_flow": 0.30,
        "quality": 0.15,
    },
    "unknown": {
        "event": 0.20,
        "technical": 0.25,
        "industry": 0.15,
        "liquidity_flow": 0.25,
        "quality": 0.15,
    },
}

for path in (CACHE, PICKS):
    path.mkdir(parents=True, exist_ok=True)


CHAN_RULES = {
    "source": "缠中说禅 PDF",
    "principles": [
        "不预测空间，只在买点出现时介入，卖点或风控出现时退出。",
        "第二类买点适合用大级别确认、次级别精确买入。",
        "第三类买点是离开中枢后的回试不破，短线更重视效率。",
        "没有趋势，没有背驰；背驰只作为转折确认，不单独追涨。",
        "风险不可消灭，只能通过系统、仓位和退出条件约束。",
    ],
    "quant_mapping": [
        "女上位: MA5 > MA10，且最好 MA10 > MA20。",
        "二买: 多头均线后第一次回踩 MA5/MA10 不破并重新收回，优先选择偏离 MA10 不大的标的。",
        "三买: 突破近 20 日箱体或中枢后，回踩不跌回箱体上沿；只突破不回踩不追。",
        "背驰: 价格创新低但 MACD 柱改善，作为二买/反转加分。",
        "卖点/风控: 涨停后大幅高开不追；跌破 MA10 或买入后两日未兑现强度时退出。",
    ],
}


CZSC_RULES = {
    "source": "waditu/czsc",
    "principles": [
        "参考 czsc 的分型、笔、中枢、信号-事件-交易框架，将单一均线信号升级为结构组合评分。",
        "两周持有更重视日线中枢突破后的回踩确认、MA20/MA30 趋势、箱体位置和背驰风险。",
        "若运行环境安装了 czsc，可进一步接入原生分型/笔/中枢；当前模型内置轻量近似，不依赖扩展成功。",
    ],
}


UZI_RULES = {
    "source": "wbh604/UZI-Skill",
    "principles": [
        "加重 UZI 的多维评分、评审团共识、游资射程、杀猪盘检测和定性风险门控。",
        "推荐度以指定价格买入后未来2周能否上涨为目标，实时价、买点纪律和下行空间直接参与评分。",
        "优先选择有趋势结构、流动性承接、题材一致性和评审团共识的股票；对模板化推广、过热追高、融资/稀释和单一催化叙事重罚。",
    ],
}


THEME_KEYWORDS = [
    "先进封装",
    "存储芯片",
    "HBM",
    "CPO",
    "光模块",
    "800G",
    "1.6T",
    "AI算力",
    "算力",
    "英伟达",
    "服务器电源",
    "数据中心",
    "液冷",
    "PCB",
    "半导体",
    "机器人",
    "人形机器人",
    "低空经济",
    "商业航天",
]


SERENITY_RULES = {
    "source": "yan-labs/serenity-aleabitoreddit",
    "principles": [
        "沿 hyperscaler AI capex 向上游追溯，而不是只买最显眼的下游龙头。",
        "优先寻找光通信/CPO、InP/化合物半导体、HBM/存储、电力/数据中心里的供应瓶颈。",
        "小市值、低关注度、供给受限、被机构定价滞后的上游环节获得更高权重。",
        "有 Mag7/头部云厂商客户、签约收入或明确量产/资格认证进展时加权。",
        "大额 ATM/持续稀释、弱交易对手、单一客户断供风险、已被情绪追高时降权。",
        "按 Serenity Skill 六步法复核：需求去噪、财务映射、错误分类小盘、错误定价验证、验证链、alpha 五维评分。",
    ],
    "calibration": "该因子来自公开研究框架，作为产业链权重，不是自动买入信号；仍需通过价格结构和风控过滤。",
}


SERENITY_UNIVERSES = {
    "a_share": [
        {"symbol": "300308", "name": "中际旭创", "role": "高速光模块/AI 数据中心", "themes": ["CPO", "800G/1.6T", "AI算力"], "lens": {"bottleneck": 7, "upstream": 6, "capex": 9, "customer": 7, "smallcap": 2, "financing": 5, "catalyst": 6}},
        {"symbol": "300502", "name": "新易盛", "role": "高速光模块/海外云厂商链", "themes": ["光模块", "800G", "AI算力"], "lens": {"bottleneck": 7, "upstream": 6, "capex": 9, "customer": 7, "smallcap": 3, "financing": 5, "catalyst": 6}},
        {"symbol": "300394", "name": "天孚通信", "role": "光器件/光引擎上游", "themes": ["光器件", "CPO", "硅光"], "lens": {"bottleneck": 8, "upstream": 8, "capex": 8, "customer": 6, "smallcap": 4, "financing": 5, "catalyst": 5}},
        {"symbol": "002281", "name": "光迅科技", "role": "光通信器件/模块", "themes": ["光模块", "硅光", "国产替代"], "lens": {"bottleneck": 6, "upstream": 6, "capex": 7, "customer": 5, "smallcap": 5, "financing": 5, "catalyst": 4}},
        {"symbol": "688498", "name": "源杰科技", "role": "激光芯片/光通信上游", "themes": ["激光芯片", "CPO", "化合物半导体"], "lens": {"bottleneck": 9, "upstream": 9, "capex": 7, "customer": 4, "smallcap": 7, "financing": 4, "catalyst": 5}},
        {"symbol": "000988", "name": "华工科技", "role": "光模块/激光加工", "themes": ["光模块", "激光", "数据中心"], "lens": {"bottleneck": 5, "upstream": 5, "capex": 7, "customer": 5, "smallcap": 4, "financing": 5, "catalyst": 4}},
        {"symbol": "300570", "name": "太辰光", "role": "光器件/连接器", "themes": ["光器件", "数据中心", "CPO"], "lens": {"bottleneck": 6, "upstream": 7, "capex": 7, "customer": 4, "smallcap": 7, "financing": 4, "catalyst": 4}},
        {"symbol": "002463", "name": "沪电股份", "role": "AI 服务器 PCB", "themes": ["PCB", "AI服务器", "数据中心"], "lens": {"bottleneck": 6, "upstream": 5, "capex": 8, "customer": 6, "smallcap": 4, "financing": 5, "catalyst": 5}},
        {"symbol": "300476", "name": "胜宏科技", "role": "AI PCB/算力硬件", "themes": ["PCB", "AI服务器", "英伟达链"], "lens": {"bottleneck": 6, "upstream": 5, "capex": 8, "customer": 6, "smallcap": 4, "financing": 5, "catalyst": 5}},
        {"symbol": "688008", "name": "澜起科技", "role": "内存接口/HBM 相关", "themes": ["HBM", "存储芯片", "AI服务器"], "lens": {"bottleneck": 7, "upstream": 7, "capex": 8, "customer": 5, "smallcap": 3, "financing": 6, "catalyst": 5}},
        {"symbol": "300475", "name": "香农芯创", "role": "存储/HBM 产业链", "themes": ["HBM", "存储芯片"], "lens": {"bottleneck": 5, "upstream": 5, "capex": 7, "customer": 3, "smallcap": 6, "financing": 4, "catalyst": 4}},
        {"symbol": "603019", "name": "中科曙光", "role": "AI 服务器/国产算力", "themes": ["AI服务器", "算力", "数据中心"], "lens": {"bottleneck": 4, "upstream": 3, "capex": 7, "customer": 5, "smallcap": 2, "financing": 5, "catalyst": 4}},
        {"symbol": "601138", "name": "工业富联", "role": "AI 服务器制造", "themes": ["AI服务器", "英伟达链"], "lens": {"bottleneck": 4, "upstream": 3, "capex": 8, "customer": 7, "smallcap": 0, "financing": 6, "catalyst": 4}},
        {"symbol": "002518", "name": "科士达", "role": "数据中心电源/储能", "themes": ["数据中心电源", "电力", "AI算力"], "lens": {"bottleneck": 5, "upstream": 5, "capex": 7, "customer": 4, "smallcap": 6, "financing": 5, "catalyst": 4}},
        {"symbol": "002837", "name": "英维克", "role": "数据中心温控/液冷", "themes": ["液冷", "数据中心", "AI算力"], "lens": {"bottleneck": 5, "upstream": 5, "capex": 7, "customer": 5, "smallcap": 5, "financing": 5, "catalyst": 5}},
    ],
    "hk": [
        {"symbol": "0981.HK", "name": "中芯国际", "role": "先进制程/国产晶圆代工", "themes": ["半导体", "AI芯片", "国产替代"], "lens": {"bottleneck": 6, "upstream": 7, "capex": 7, "customer": 5, "smallcap": 1, "financing": 5, "catalyst": 4}},
        {"symbol": "1347.HK", "name": "华虹半导体", "role": "特色工艺/功率半导体代工", "themes": ["半导体", "功率器件"], "lens": {"bottleneck": 5, "upstream": 6, "capex": 5, "customer": 4, "smallcap": 3, "financing": 5, "catalyst": 3}},
        {"symbol": "2018.HK", "name": "瑞声科技", "role": "光学/声学/精密制造", "themes": ["光学", "AI终端"], "lens": {"bottleneck": 4, "upstream": 4, "capex": 4, "customer": 5, "smallcap": 3, "financing": 5, "catalyst": 3}},
        {"symbol": "2382.HK", "name": "舜宇光学科技", "role": "光学零部件/车载与手机镜头", "themes": ["光学", "机器人视觉", "AI终端"], "lens": {"bottleneck": 5, "upstream": 5, "capex": 4, "customer": 5, "smallcap": 2, "financing": 5, "catalyst": 3}},
        {"symbol": "0763.HK", "name": "中兴通讯", "role": "通信设备/数据中心网络", "themes": ["通信设备", "AI网络"], "lens": {"bottleneck": 4, "upstream": 4, "capex": 5, "customer": 5, "smallcap": 2, "financing": 5, "catalyst": 3}},
        {"symbol": "0728.HK", "name": "中国电信", "role": "云/算力基础设施", "themes": ["云计算", "数据中心", "算力"], "lens": {"bottleneck": 3, "upstream": 2, "capex": 5, "customer": 4, "smallcap": 0, "financing": 6, "catalyst": 2}},
        {"symbol": "1024.HK", "name": "快手-W", "role": "AI 应用/内容平台", "themes": ["AI应用", "互联网"], "lens": {"bottleneck": 2, "upstream": 1, "capex": 4, "customer": 3, "smallcap": 1, "financing": 5, "catalyst": 3}},
        {"symbol": "0700.HK", "name": "腾讯控股", "role": "云/AI 应用/互联网平台", "themes": ["AI应用", "云计算"], "lens": {"bottleneck": 2, "upstream": 1, "capex": 5, "customer": 4, "smallcap": 0, "financing": 7, "catalyst": 3}},
    ],
    "us": [
        {"symbol": "SIVE.ST", "name": "Sivers Semiconductors", "role": "CPO CW/DFB 激光器", "themes": ["CPO", "Photonics", "merchant laser"], "lens": {"bottleneck": 10, "upstream": 10, "capex": 9, "customer": 7, "smallcap": 8, "financing": 4, "catalyst": 8}},
        {"symbol": "AAOI", "name": "Applied Optoelectronics", "role": "美国光模块/激光器", "themes": ["1.6T", "Photonics", "AI datacenter"], "lens": {"bottleneck": 8, "upstream": 7, "capex": 9, "customer": 8, "smallcap": 6, "financing": 1, "catalyst": 7}},
        {"symbol": "LITE", "name": "Lumentum", "role": "OCS/光器件/CPO", "themes": ["CPO", "OCS", "Google TPU"], "lens": {"bottleneck": 8, "upstream": 7, "capex": 9, "customer": 8, "smallcap": 3, "financing": 5, "catalyst": 5}},
        {"symbol": "COHR", "name": "Coherent", "role": "多元光子/激光/材料", "themes": ["Photonics", "CPO", "materials"], "lens": {"bottleneck": 7, "upstream": 7, "capex": 8, "customer": 7, "smallcap": 2, "financing": 5, "catalyst": 4}},
        {"symbol": "AXTI", "name": "AXT", "role": "InP/GaAs 衬底", "themes": ["InP substrate", "compound semi"], "lens": {"bottleneck": 10, "upstream": 10, "capex": 8, "customer": 5, "smallcap": 9, "financing": 3, "catalyst": 6}},
        {"symbol": "SOI", "name": "Solaris Energy Infrastructure", "role": "AI 电力/能源基础设施", "themes": ["power", "grid", "AI datacenter"], "lens": {"bottleneck": 7, "upstream": 6, "capex": 8, "customer": 5, "smallcap": 6, "financing": 5, "catalyst": 5}},
        {"symbol": "NBIS", "name": "Nebius", "role": "neocloud/AI 云", "themes": ["neocloud", "AI datacenter"], "lens": {"bottleneck": 5, "upstream": 3, "capex": 8, "customer": 8, "smallcap": 5, "financing": 8, "catalyst": 6}},
        {"symbol": "MU", "name": "Micron", "role": "HBM/DRAM/NAND", "themes": ["HBM", "memory"], "lens": {"bottleneck": 7, "upstream": 6, "capex": 8, "customer": 6, "smallcap": 1, "financing": 6, "catalyst": 5}},
        {"symbol": "SNDK", "name": "Sandisk", "role": "NAND/存储周期", "themes": ["NAND", "memory"], "lens": {"bottleneck": 6, "upstream": 5, "capex": 6, "customer": 4, "smallcap": 4, "financing": 5, "catalyst": 5}},
        {"symbol": "VST", "name": "Vistra", "role": "AI 电力/核电受益", "themes": ["power", "grid", "AI datacenter"], "lens": {"bottleneck": 6, "upstream": 5, "capex": 7, "customer": 5, "smallcap": 1, "financing": 6, "catalyst": 4}},
        {"symbol": "CEG", "name": "Constellation Energy", "role": "AI 电力/核电 PPA", "themes": ["power", "nuclear", "AI datacenter"], "lens": {"bottleneck": 6, "upstream": 5, "capex": 7, "customer": 6, "smallcap": 0, "financing": 6, "catalyst": 4}},
        {"symbol": "IREN", "name": "IREN", "role": "AI 数据中心/矿企转型", "themes": ["neocloud", "AI datacenter"], "lens": {"bottleneck": 4, "upstream": 2, "capex": 7, "customer": 4, "smallcap": 5, "financing": -5, "catalyst": 3}},
        {"symbol": "CRWV", "name": "CoreWeave", "role": "GPU 云/AI 基建", "themes": ["neocloud", "GPU cloud"], "lens": {"bottleneck": 4, "upstream": 2, "capex": 8, "customer": 6, "smallcap": 1, "financing": -3, "catalyst": 4}},
    ],
}

SERENITY_A_BY_CODE = {item["symbol"]: item for item in SERENITY_UNIVERSES["a_share"]}

SERENITY_MARKET_POLICY = {
    "a_share": {
        "lens_weight": 1.25,
        "chan_weight": 0.75,
        "hard_penalty": 8,
        "threshold": 62,
        "ma10_limit": 12.0,
        "pct5_limit": 20.0,
        "change_limit": 10.5,
    },
    "hk": {
        "lens_weight": 1.0,
        "chan_weight": 0.86,
        "hard_penalty": 9,
        "threshold": 64,
        "ma10_limit": 10.0,
        "pct5_limit": 16.0,
        "change_limit": 8.5,
    },
    "us": {
        "lens_weight": 1.0,
        "chan_weight": 0.86,
        "hard_penalty": 9,
        "threshold": 66,
        "ma10_limit": 10.0,
        "pct5_limit": 22.0,
        "change_limit": 14.0,
    },
}

HK_BROAD_UNIVERSE = [
    {"symbol": "0005.HK", "name": "汇丰控股", "role": "金融/高流动性权重", "themes": ["金融", "高股息"]},
    {"symbol": "0011.HK", "name": "恒生银行", "role": "金融/本地银行", "themes": ["金融", "高股息"]},
    {"symbol": "0388.HK", "name": "香港交易所", "role": "交易所/市场活跃度", "themes": ["金融科技", "港股活跃度"]},
    {"symbol": "0939.HK", "name": "建设银行", "role": "银行/高股息", "themes": ["金融", "高股息"]},
    {"symbol": "1398.HK", "name": "工商银行", "role": "银行/高股息", "themes": ["金融", "高股息"]},
    {"symbol": "2318.HK", "name": "中国平安", "role": "保险/金融权重", "themes": ["保险", "金融"]},
    {"symbol": "1299.HK", "name": "友邦保险", "role": "保险/消费金融", "themes": ["保险", "金融"]},
    {"symbol": "0941.HK", "name": "中国移动", "role": "运营商/算力基础设施", "themes": ["云计算", "算力", "高股息"]},
    {"symbol": "0992.HK", "name": "联想集团", "role": "AI PC/服务器", "themes": ["AI终端", "服务器"]},
    {"symbol": "1810.HK", "name": "小米集团-W", "role": "AI终端/智能汽车", "themes": ["AI终端", "汽车电子"]},
    {"symbol": "3690.HK", "name": "美团-W", "role": "本地生活/AI应用", "themes": ["互联网", "AI应用"]},
    {"symbol": "9618.HK", "name": "京东集团-SW", "role": "电商/物流科技", "themes": ["互联网", "物流科技"]},
    {"symbol": "9988.HK", "name": "阿里巴巴-W", "role": "云/AI应用/电商", "themes": ["云计算", "AI应用"]},
    {"symbol": "9999.HK", "name": "网易-S", "role": "游戏/AI内容", "themes": ["AI应用", "游戏"]},
    {"symbol": "9888.HK", "name": "百度集团-SW", "role": "AI模型/自动驾驶", "themes": ["AI应用", "自动驾驶"]},
    {"symbol": "6618.HK", "name": "京东健康", "role": "互联网医疗", "themes": ["AI医疗", "互联网"]},
    {"symbol": "9626.HK", "name": "哔哩哔哩-W", "role": "内容平台/AI应用", "themes": ["AI应用", "互联网"]},
    {"symbol": "9992.HK", "name": "泡泡玛特", "role": "消费/出海", "themes": ["消费", "出海"]},
    {"symbol": "1211.HK", "name": "比亚迪股份", "role": "新能源车/电池", "themes": ["新能源车", "电池"]},
    {"symbol": "9866.HK", "name": "蔚来-SW", "role": "新能源车", "themes": ["新能源车", "智能驾驶"]},
    {"symbol": "2015.HK", "name": "理想汽车-W", "role": "新能源车/智能驾驶", "themes": ["新能源车", "智能驾驶"]},
    {"symbol": "9868.HK", "name": "小鹏汽车-W", "role": "新能源车/智能驾驶", "themes": ["新能源车", "智能驾驶"]},
    {"symbol": "2333.HK", "name": "长城汽车", "role": "汽车/出海", "themes": ["汽车", "出海"]},
    {"symbol": "0175.HK", "name": "吉利汽车", "role": "汽车/智能化", "themes": ["汽车", "智能驾驶"]},
    {"symbol": "0883.HK", "name": "中国海洋石油", "role": "能源/高股息", "themes": ["能源", "高股息"]},
    {"symbol": "0857.HK", "name": "中国石油股份", "role": "能源/高股息", "themes": ["能源", "高股息"]},
    {"symbol": "1088.HK", "name": "中国神华", "role": "煤炭/电力", "themes": ["电力", "高股息"]},
    {"symbol": "2899.HK", "name": "紫金矿业", "role": "铜金矿/资源", "themes": ["资源", "铜"]},
    {"symbol": "1919.HK", "name": "中远海控", "role": "航运/周期", "themes": ["航运", "周期"]},
    {"symbol": "2319.HK", "name": "蒙牛乳业", "role": "消费", "themes": ["消费"]},
    {"symbol": "2020.HK", "name": "安踏体育", "role": "消费/服饰", "themes": ["消费", "出海"]},
    {"symbol": "2331.HK", "name": "李宁", "role": "消费/服饰", "themes": ["消费"]},
    {"symbol": "2269.HK", "name": "药明生物", "role": "创新药/CXO", "themes": ["创新药", "医疗"]},
    {"symbol": "1177.HK", "name": "中国生物制药", "role": "创新药", "themes": ["创新药", "医疗"]},
    {"symbol": "1093.HK", "name": "石药集团", "role": "创新药", "themes": ["创新药", "医疗"]},
    {"symbol": "2359.HK", "name": "药明康德", "role": "CXO", "themes": ["创新药", "医疗"]},
    {"symbol": "3759.HK", "name": "康龙化成", "role": "CXO", "themes": ["创新药", "医疗"]},
    {"symbol": "0268.HK", "name": "金蝶国际", "role": "企业软件/AI应用", "themes": ["AI应用", "软件"]},
    {"symbol": "0020.HK", "name": "商汤-W", "role": "AI模型/视觉", "themes": ["AI应用", "机器视觉"]},
    {"symbol": "1347.HK", "name": "华虹半导体", "role": "特色工艺/功率半导体", "themes": ["半导体", "功率器件"]},
]

US_BROAD_UNIVERSE = [
    {"symbol": "NVDA", "name": "NVIDIA", "role": "GPU/AI算力核心", "themes": ["AI芯片", "GPU", "AI datacenter"]},
    {"symbol": "AMD", "name": "AMD", "role": "GPU/CPU/AI服务器", "themes": ["AI芯片", "GPU"]},
    {"symbol": "AVGO", "name": "Broadcom", "role": "ASIC/网络/AI连接", "themes": ["ASIC", "AI网络", "半导体"]},
    {"symbol": "MRVL", "name": "Marvell", "role": "数据中心网络/ASIC", "themes": ["AI网络", "ASIC"]},
    {"symbol": "TSM", "name": "TSMC", "role": "先进制程代工", "themes": ["半导体", "AI芯片"]},
    {"symbol": "ASML", "name": "ASML", "role": "EUV设备", "themes": ["半导体设备", "上游瓶颈"]},
    {"symbol": "AMAT", "name": "Applied Materials", "role": "半导体设备", "themes": ["半导体设备"]},
    {"symbol": "LRCX", "name": "Lam Research", "role": "半导体设备", "themes": ["半导体设备"]},
    {"symbol": "KLAC", "name": "KLA", "role": "检测设备", "themes": ["半导体设备"]},
    {"symbol": "ARM", "name": "Arm", "role": "CPU IP/AI终端", "themes": ["AI芯片", "IP"]},
    {"symbol": "SMCI", "name": "Super Micro Computer", "role": "AI服务器", "themes": ["AI服务器", "AI datacenter"]},
    {"symbol": "DELL", "name": "Dell", "role": "AI服务器", "themes": ["AI服务器"]},
    {"symbol": "HPE", "name": "HPE", "role": "服务器/网络", "themes": ["AI服务器", "网络"]},
    {"symbol": "ANET", "name": "Arista Networks", "role": "AI数据中心交换机", "themes": ["AI网络", "数据中心"]},
    {"symbol": "CSCO", "name": "Cisco", "role": "网络设备", "themes": ["AI网络"]},
    {"symbol": "ORCL", "name": "Oracle", "role": "云/数据库/AI基建", "themes": ["云计算", "AI datacenter"]},
    {"symbol": "MSFT", "name": "Microsoft", "role": "云/AI应用", "themes": ["云计算", "AI应用"]},
    {"symbol": "GOOGL", "name": "Alphabet", "role": "云/TPU/AI应用", "themes": ["云计算", "AI芯片"]},
    {"symbol": "META", "name": "Meta", "role": "AI capex/广告", "themes": ["AI应用", "AI datacenter"]},
    {"symbol": "AMZN", "name": "Amazon", "role": "AWS/AI云", "themes": ["云计算", "AI datacenter"]},
    {"symbol": "AAPL", "name": "Apple", "role": "AI终端", "themes": ["AI终端", "消费电子"]},
    {"symbol": "TSLA", "name": "Tesla", "role": "自动驾驶/机器人", "themes": ["自动驾驶", "机器人"]},
    {"symbol": "PLTR", "name": "Palantir", "role": "AI软件/政府企业", "themes": ["AI应用", "软件"]},
    {"symbol": "SNOW", "name": "Snowflake", "role": "数据云", "themes": ["AI应用", "数据"]},
    {"symbol": "DDOG", "name": "Datadog", "role": "云监控/AI运维", "themes": ["软件", "AI应用"]},
    {"symbol": "NET", "name": "Cloudflare", "role": "边缘云/AI网络", "themes": ["云计算", "AI网络"]},
    {"symbol": "CRWD", "name": "CrowdStrike", "role": "AI安全", "themes": ["网络安全", "AI应用"]},
    {"symbol": "PANW", "name": "Palo Alto Networks", "role": "网络安全", "themes": ["网络安全", "AI应用"]},
    {"symbol": "NOW", "name": "ServiceNow", "role": "企业AI流程", "themes": ["AI应用", "软件"]},
    {"symbol": "ADBE", "name": "Adobe", "role": "生成式AI软件", "themes": ["AI应用", "软件"]},
    {"symbol": "CRM", "name": "Salesforce", "role": "企业AI软件", "themes": ["AI应用", "软件"]},
    {"symbol": "MDB", "name": "MongoDB", "role": "AI应用数据层", "themes": ["数据", "软件"]},
    {"symbol": "RBLX", "name": "Roblox", "role": "AI内容/平台", "themes": ["AI应用", "内容"]},
    {"symbol": "APP", "name": "AppLovin", "role": "AI广告", "themes": ["AI应用", "广告"]},
    {"symbol": "TTD", "name": "The Trade Desk", "role": "广告科技", "themes": ["AI应用", "广告"]},
    {"symbol": "QCOM", "name": "Qualcomm", "role": "AI终端芯片", "themes": ["AI终端", "半导体"]},
    {"symbol": "TXN", "name": "Texas Instruments", "role": "模拟芯片", "themes": ["半导体", "工业"]},
    {"symbol": "ADI", "name": "Analog Devices", "role": "模拟芯片", "themes": ["半导体", "工业"]},
    {"symbol": "ON", "name": "ON Semiconductor", "role": "功率半导体/汽车", "themes": ["功率器件", "汽车电子"]},
    {"symbol": "MPWR", "name": "Monolithic Power", "role": "AI服务器电源芯片", "themes": ["电源", "AI服务器"]},
    {"symbol": "ALAB", "name": "Astera Labs", "role": "AI连接/CXL", "themes": ["AI网络", "半导体"]},
    {"symbol": "GFS", "name": "GlobalFoundries", "role": "特色工艺代工", "themes": ["半导体"]},
    {"symbol": "INTC", "name": "Intel", "role": "CPU/晶圆代工", "themes": ["半导体", "AI芯片"]},
    {"symbol": "WDC", "name": "Western Digital", "role": "存储/NAND", "themes": ["存储", "AI datacenter"]},
    {"symbol": "STX", "name": "Seagate", "role": "HDD/数据中心存储", "themes": ["存储", "AI datacenter"]},
    {"symbol": "CLS", "name": "Celestica", "role": "AI服务器/电子制造", "themes": ["AI服务器", "制造"]},
    {"symbol": "FLEX", "name": "Flex", "role": "电子制造/AI硬件", "themes": ["AI服务器", "制造"]},
    {"symbol": "JBL", "name": "Jabil", "role": "电子制造", "themes": ["AI服务器", "制造"]},
    {"symbol": "ETN", "name": "Eaton", "role": "数据中心电力", "themes": ["电力", "AI datacenter"]},
    {"symbol": "PWR", "name": "Quanta Services", "role": "电网建设", "themes": ["电力", "AI datacenter"]},
    {"symbol": "GEV", "name": "GE Vernova", "role": "电力设备", "themes": ["电力", "AI datacenter"]},
    {"symbol": "NRG", "name": "NRG Energy", "role": "电力", "themes": ["电力", "AI datacenter"]},
    {"symbol": "TLN", "name": "Talen Energy", "role": "AI电力/核电", "themes": ["电力", "核电"]},
    {"symbol": "OKLO", "name": "Oklo", "role": "核能/小堆", "themes": ["核电", "电力"]},
    {"symbol": "SMR", "name": "NuScale Power", "role": "小型核反应堆", "themes": ["核电", "电力"]},
    {"symbol": "CCJ", "name": "Cameco", "role": "铀/核燃料", "themes": ["核电", "资源"]},
    {"symbol": "APLD", "name": "Applied Digital", "role": "AI数据中心", "themes": ["neocloud", "AI datacenter"]},
    {"symbol": "CORZ", "name": "Core Scientific", "role": "AI数据中心/矿企转型", "themes": ["neocloud", "AI datacenter"]},
    {"symbol": "CIFR", "name": "Cipher Mining", "role": "AI数据中心/矿企转型", "themes": ["neocloud", "AI datacenter"]},
    {"symbol": "HUT", "name": "Hut 8", "role": "AI数据中心/矿企转型", "themes": ["neocloud", "AI datacenter"]},
    {"symbol": "RIOT", "name": "Riot Platforms", "role": "电力/矿企转型", "themes": ["neocloud", "电力"]},
    {"symbol": "IONQ", "name": "IonQ", "role": "量子计算", "themes": ["量子计算", "AI应用"]},
    {"symbol": "QBTS", "name": "D-Wave Quantum", "role": "量子计算", "themes": ["量子计算"]},
    {"symbol": "RGTI", "name": "Rigetti Computing", "role": "量子计算", "themes": ["量子计算"]},
    {"symbol": "RKLB", "name": "Rocket Lab", "role": "商业航天", "themes": ["商业航天"]},
    {"symbol": "ASTS", "name": "AST SpaceMobile", "role": "卫星通信", "themes": ["商业航天", "通信"]},
    {"symbol": "ACHR", "name": "Archer Aviation", "role": "eVTOL", "themes": ["低空经济", "航空"]},
    {"symbol": "JOBY", "name": "Joby Aviation", "role": "eVTOL", "themes": ["低空经济", "航空"]},
    {"symbol": "ISRG", "name": "Intuitive Surgical", "role": "手术机器人", "themes": ["机器人", "医疗"]},
    {"symbol": "TER", "name": "Teradyne", "role": "测试设备/机器人", "themes": ["机器人", "半导体设备"]},
    {"symbol": "ROK", "name": "Rockwell Automation", "role": "工业自动化", "themes": ["机器人", "工业"]},
]

HK_AI_EXPANSION_UNIVERSE = [
    {"symbol": "0522.HK", "name": "ASMPT", "role": "半导体封装设备/先进封装", "themes": ["半导体设备", "先进封装", "AI芯片"]},
    {"symbol": "0285.HK", "name": "比亚迪电子", "role": "AI终端/电子制造", "themes": ["AI终端", "消费电子", "机器人"]},
    {"symbol": "1478.HK", "name": "丘钛科技", "role": "摄像头模组/机器视觉", "themes": ["机器视觉", "AI终端", "机器人视觉"]},
    {"symbol": "1882.HK", "name": "海天国际", "role": "工业设备/自动化制造", "themes": ["机器人", "工业自动化"]},
    {"symbol": "3888.HK", "name": "金山软件", "role": "办公软件/AI应用", "themes": ["AI应用", "软件", "办公AI"]},
    {"symbol": "0772.HK", "name": "阅文集团", "role": "AI内容/IP平台", "themes": ["AI应用", "内容", "游戏"]},
    {"symbol": "0777.HK", "name": "网龙", "role": "教育科技/AI内容", "themes": ["AI教育", "AI应用", "游戏"]},
    {"symbol": "2400.HK", "name": "心动公司", "role": "游戏/AI内容生产", "themes": ["AI应用", "游戏", "内容"]},
    {"symbol": "9698.HK", "name": "万国数据-SW", "role": "数据中心/云基础设施", "themes": ["数据中心", "云计算", "AI datacenter"]},
    {"symbol": "6682.HK", "name": "第四范式", "role": "企业AI平台", "themes": ["AI应用", "大模型", "企业软件"]},
    {"symbol": "2158.HK", "name": "医渡科技", "role": "AI医疗/医疗数据", "themes": ["AI医疗", "数据", "AI应用"]},
    {"symbol": "6608.HK", "name": "百融云-W", "role": "金融AI/决策智能", "themes": ["AI应用", "金融科技", "数据"]},
    {"symbol": "9923.HK", "name": "移卡", "role": "支付科技/AI营销", "themes": ["金融科技", "AI应用"]},
    {"symbol": "9990.HK", "name": "祖龙娱乐", "role": "游戏/AI内容", "themes": ["游戏", "AI应用", "内容"]},
    {"symbol": "6610.HK", "name": "飞天云动", "role": "AR/VR内容与营销", "themes": ["AI应用", "空间计算", "内容"]},
    {"symbol": "9880.HK", "name": "优必选", "role": "人形机器人/服务机器人", "themes": ["机器人", "人形机器人", "AI终端"]},
]

US_AI_EXPANSION_UNIVERSE = [
    {"symbol": "VRT", "name": "Vertiv", "role": "AI数据中心电源/散热", "themes": ["电力", "液冷", "AI datacenter"]},
    {"symbol": "FIX", "name": "Comfort Systems", "role": "数据中心机电工程", "themes": ["电力", "数据中心", "AI datacenter"]},
    {"symbol": "MOD", "name": "Modine", "role": "数据中心热管理", "themes": ["液冷", "热管理", "AI datacenter"]},
    {"symbol": "EQIX", "name": "Equinix", "role": "数据中心REIT", "themes": ["数据中心", "云计算"]},
    {"symbol": "DLR", "name": "Digital Realty", "role": "数据中心REIT", "themes": ["数据中心", "云计算"]},
    {"symbol": "CDNS", "name": "Cadence", "role": "EDA/芯片设计软件", "themes": ["EDA", "AI芯片", "软件"]},
    {"symbol": "SNPS", "name": "Synopsys", "role": "EDA/IP/芯片设计软件", "themes": ["EDA", "AI芯片", "软件"]},
    {"symbol": "KEYS", "name": "Keysight", "role": "高速通信/半导体测试", "themes": ["测试设备", "AI网络", "半导体设备"]},
    {"symbol": "ONTO", "name": "Onto Innovation", "role": "先进封装检测量测", "themes": ["半导体设备", "先进封装"]},
    {"symbol": "CAMT", "name": "Camtek", "role": "先进封装检测", "themes": ["半导体设备", "先进封装", "AI芯片"]},
    {"symbol": "ACLS", "name": "Axcelis", "role": "离子注入设备", "themes": ["半导体设备", "功率器件"]},
    {"symbol": "AEHR", "name": "Aehr Test Systems", "role": "功率半导体/SiC测试", "themes": ["半导体设备", "功率器件"]},
    {"symbol": "FORM", "name": "FormFactor", "role": "晶圆探针卡/测试", "themes": ["半导体设备", "测试设备"]},
    {"symbol": "TSEM", "name": "Tower Semiconductor", "role": "特色工艺代工", "themes": ["半导体", "模拟芯片"]},
    {"symbol": "CRDO", "name": "Credo Technology", "role": "高速互连/SerDes/AEC", "themes": ["AI网络", "数据中心", "半导体"]},
    {"symbol": "MCHP", "name": "Microchip", "role": "MCU/连接芯片", "themes": ["半导体", "工业"]},
    {"symbol": "NXPI", "name": "NXP", "role": "汽车/边缘AI芯片", "themes": ["汽车电子", "AI终端", "半导体"]},
    {"symbol": "STM", "name": "STMicroelectronics", "role": "功率/汽车半导体", "themes": ["功率器件", "汽车电子"]},
    {"symbol": "SITM", "name": "SiTime", "role": "精密时钟芯片", "themes": ["半导体", "AI网络"]},
    {"symbol": "IOT", "name": "Samsara", "role": "工业物联网/AI车队", "themes": ["AI应用", "工业软件", "物联网"]},
    {"symbol": "AI", "name": "C3.ai", "role": "企业AI应用", "themes": ["AI应用", "软件"]},
    {"symbol": "SOUN", "name": "SoundHound AI", "role": "语音AI", "themes": ["AI应用", "语音AI"]},
    {"symbol": "BBAI", "name": "BigBear.ai", "role": "国防/决策AI", "themes": ["AI应用", "国防科技"]},
    {"symbol": "PATH", "name": "UiPath", "role": "RPA/企业自动化", "themes": ["AI应用", "自动化", "软件"]},
    {"symbol": "TEM", "name": "Tempus AI", "role": "AI医疗数据", "themes": ["AI医疗", "数据", "AI应用"]},
    {"symbol": "SYM", "name": "Symbotic", "role": "仓储机器人", "themes": ["机器人", "自动化"]},
    {"symbol": "SERV", "name": "Serve Robotics", "role": "配送机器人", "themes": ["机器人", "自动驾驶"]},
    {"symbol": "FIG", "name": "Figma", "role": "AI设计协作软件", "themes": ["AI应用", "软件", "设计工具"]},
]

HK_TECH_AI_EXTRA_ROWS = [
    ("01385.HK", "上海复旦", "FPGA/集成电路设计", ["半导体", "AI芯片", "国产替代"]),
    ("01415.HK", "高伟电子", "摄像头模组/AI终端", ["机器视觉", "AI终端"]),
    ("01523.HK", "珩湾科技", "网络设备/边缘连接", ["AI网络", "物联网"]),
    ("01675.HK", "亚信科技", "通信软件/运营商AI", ["AI应用", "软件", "通信"]),
    ("01860.HK", "汇量科技", "AI广告/营销科技", ["AI应用", "广告"]),
    ("01896.HK", "猫眼娱乐", "AI内容/票务平台", ["AI应用", "内容"]),
    ("02013.HK", "微盟集团", "SaaS/AI营销", ["AI应用", "软件", "广告"]),
    ("02121.HK", "创新奇智", "工业AI平台", ["AI应用", "工业软件"]),
    ("02192.HK", "医脉通", "医疗数据/AI医疗", ["AI医疗", "数据"]),
    ("02252.HK", "微创机器人-B", "手术机器人", ["机器人", "AI医疗"]),
    ("02369.HK", "酷派集团", "智能终端", ["AI终端", "消费电子"]),
    ("02390.HK", "知乎-W", "AI内容社区", ["AI应用", "内容"]),
    ("02423.HK", "贝壳-W", "居住科技/AI服务", ["AI应用", "互联网"]),
    ("02498.HK", "速腾聚创", "激光雷达/机器人视觉", ["机器视觉", "自动驾驶", "机器人"]),
    ("02518.HK", "汽车之家-S", "汽车互联网/智能车生态", ["AI应用", "汽车电子"]),
    ("02618.HK", "京东物流", "物流自动化/机器人", ["机器人", "物流科技", "AI应用"]),
    ("00327.HK", "百富环球", "支付终端/金融科技", ["金融科技", "AI终端"]),
    ("00354.HK", "中国软件国际", "软件外包/AI应用", ["AI应用", "软件"]),
    ("00552.HK", "中国通信服务", "通信工程/数据中心服务", ["数据中心", "通信", "AI网络"]),
    ("00669.HK", "创科实业", "智能工具/工业自动化", ["机器人", "工业自动化"]),
    ("00696.HK", "中国民航信息网络", "航空IT/数据平台", ["AI应用", "数据"]),
    ("00856.HK", "伟仕佳杰", "ICT分销/企业IT", ["云计算", "AI服务器"]),
    ("00909.HK", "明源云", "地产SaaS/企业软件", ["AI应用", "软件"]),
    ("01119.HK", "创梦天地", "游戏/AI内容", ["游戏", "AI应用"]),
    ("01137.HK", "香港科技探索", "电商科技/物流", ["互联网", "物流科技"]),
    ("01263.HK", "柏能集团", "显卡/AI硬件", ["AI服务器", "GPU", "硬件"]),
    ("01316.HK", "耐世特", "智能转向/汽车电子", ["汽车电子", "自动驾驶"]),
    ("01797.HK", "东方甄选", "AI内容电商", ["AI应用", "内容", "电商"]),
    ("01833.HK", "平安好医生", "AI医疗/互联网医疗", ["AI医疗", "互联网"]),
    ("02096.HK", "先声药业", "AI制药/创新药", ["AI医疗", "创新药"]),
    ("02160.HK", "心通医疗-B", "医疗器械/机器人手术生态", ["AI医疗", "医疗器械"]),
    ("02171.HK", "科济药业-B", "创新药/细胞治疗", ["AI医疗", "创新药"]),
    ("02269.HK", "药明合联", "生物偶联药/CXO", ["AI医疗", "创新药"]),
    ("02357.HK", "中航科工", "航空科技/高端制造", ["商业航天", "工业自动化"]),
    ("02402.HK", "亿华通", "氢能/车载系统", ["汽车电子", "能源科技"]),
    ("02469.HK", "粉笔", "AI教育", ["AI教育", "AI应用"]),
    ("02500.HK", "启明医疗-B", "医疗器械", ["AI医疗", "医疗器械"]),
    ("02552.HK", "华领医药-B", "AI医疗/创新药", ["AI医疗", "创新药"]),
    ("03347.HK", "泰格医药", "CXO/临床数据", ["AI医疗", "创新药"]),
    ("03606.HK", "福耀玻璃", "汽车电子/智能车供应链", ["汽车电子", "智能驾驶"]),
    ("03690.HK", "美团-W", "AI应用/本地生活", ["AI应用", "互联网"]),
    ("03759.HK", "康龙化成", "CXO/AI制药", ["AI医疗", "创新药"]),
    ("06060.HK", "众安在线", "保险科技/AI风控", ["金融科技", "AI应用"]),
    ("06098.HK", "碧桂园服务", "服务机器人/物联网", ["机器人", "物联网"]),
    ("06160.HK", "百济神州", "创新药/AI研发", ["AI医疗", "创新药"]),
    ("06618.HK", "京东健康", "AI医疗/互联网医疗", ["AI医疗", "互联网"]),
    ("06690.HK", "海尔智家", "智能家居/AI终端", ["AI终端", "物联网"]),
    ("06855.HK", "亚盛医药-B", "创新药/AI研发", ["AI医疗", "创新药"]),
    ("09618.HK", "京东集团-SW", "AI零售/物流科技", ["AI应用", "物流科技"]),
    ("09626.HK", "哔哩哔哩-W", "AI内容/社区", ["AI应用", "内容"]),
    ("09666.HK", "金科服务", "智慧社区/物联网", ["物联网", "AI应用"]),
    ("09698.HK", "万国数据-SW", "数据中心", ["数据中心", "AI datacenter"]),
    ("09868.HK", "小鹏汽车-W", "自动驾驶/机器人汽车", ["自动驾驶", "AI终端"]),
    ("09866.HK", "蔚来-SW", "智能车/自动驾驶", ["自动驾驶", "AI终端"]),
    ("09888.HK", "百度集团-SW", "大模型/自动驾驶", ["大模型", "自动驾驶", "AI应用"]),
    ("09899.HK", "云音乐", "AI内容/音乐平台", ["AI应用", "内容"]),
    ("09926.HK", "康方生物", "创新药/AI医疗", ["AI医疗", "创新药"]),
    ("09959.HK", "联易融科技-W", "供应链金融科技", ["金融科技", "AI应用"]),
    ("09961.HK", "携程集团-S", "AI旅行/互联网平台", ["AI应用", "互联网"]),
    ("09966.HK", "康宁杰瑞制药-B", "创新药", ["AI医疗", "创新药"]),
    ("09969.HK", "诺诚健华", "创新药", ["AI医疗", "创新药"]),
    ("09995.HK", "荣昌生物", "创新药", ["AI医疗", "创新药"]),
    ("09988.HK", "阿里巴巴-W", "云/大模型/电商AI", ["云计算", "大模型", "AI应用"]),
    ("09999.HK", "网易-S", "游戏/AI内容", ["游戏", "AI应用"]),
    ("08083.HK", "中国有赞", "SaaS/AI营销", ["AI应用", "软件", "广告"]),
    ("08088.HK", "八零八八投资", "科技投资", ["科技投资"]),
    ("08110.HK", "中国科技产业集团", "科技产业", ["科技投资"]),
    ("08158.HK", "中国再生医学", "医疗科技", ["AI医疗"]),
    ("08267.HK", "蓝港互动", "游戏/AI内容", ["游戏", "AI应用"]),
    ("08357.HK", "REPUBLIC HC", "医疗科技", ["AI医疗"]),
    ("08446.HK", "ITP HOLDINGS", "企业IT服务", ["软件", "AI应用"]),
    ("08475.HK", "千盛集团控股", "数字营销", ["AI应用", "广告"]),
    ("08606.HK", "倢冠控股", "IT解决方案", ["软件", "云计算"]),
    ("09633.HK", "农夫山泉", "智能消费供应链", ["消费科技"]),
    ("09668.HK", "渤海银行", "金融科技", ["金融科技"]),
    ("09699.HK", "顺丰同城", "即时物流/自动化", ["物流科技", "AI应用"]),
    ("09896.HK", "名创优品", "智能零售/出海", ["消费科技", "AI应用"]),
    ("09922.HK", "九毛九", "智能餐饮供应链", ["消费科技"]),
    ("09930.HK", "宏信建发", "工业数字化", ["工业软件", "物联网"]),
    ("09960.HK", "康圣环球", "医疗检测数据", ["AI医疗", "数据"]),
    ("09987.HK", "百胜中国", "智能餐饮/供应链", ["AI应用", "消费科技"]),
    ("09990.HK", "祖龙娱乐", "游戏/AI内容", ["游戏", "AI应用"]),
    ("09997.HK", "康基医疗", "医疗器械/手术生态", ["AI医疗", "医疗器械"]),
    ("02486.HK", "普乐师集团控股", "数字营销/数据服务", ["AI应用", "广告"]),
    ("02505.HK", "EDA集团控股", "跨境电商科技", ["AI应用", "电商"]),
    ("02533.HK", "黑芝麻智能", "自动驾驶AI芯片", ["AI芯片", "自动驾驶", "汽车电子"]),
    ("02536.HK", "经纬天地", "电信网络支持", ["AI网络", "通信"]),
    ("02545.HK", "中赣通信", "通信工程/算力网络", ["AI网络", "通信"]),
    ("02556.HK", "迈富时", "营销SaaS/AI销售", ["AI应用", "软件", "广告"]),
    ("02577.HK", "英诺赛科", "功率半导体/GaN", ["功率器件", "半导体"]),
]

US_TECH_AI_EXTRA_ROWS = [
    ("ADI", "Analog Devices", "模拟芯片/工业AI", ["半导体", "工业"]),
    ("AIP", "Arteris", "芯片互连IP", ["AI芯片", "IP", "半导体"]),
    ("ALGM", "Allegro MicroSystems", "汽车/工业传感芯片", ["汽车电子", "半导体"]),
    ("AMBA", "Ambarella", "边缘AI视觉芯片", ["AI芯片", "机器视觉"]),
    ("APPF", "AppFolio", "垂直SaaS/AI应用", ["AI应用", "软件"]),
    ("ARBE", "Arbe Robotics", "4D雷达/自动驾驶", ["自动驾驶", "机器视觉"]),
    ("ARQQ", "Arqit Quantum", "量子安全", ["量子计算", "网络安全"]),
    ("ARW", "Arrow Electronics", "半导体/电子元器件分销", ["半导体", "硬件"]),
    ("ASAN", "Asana", "AI协作软件", ["AI应用", "软件"]),
    ("ASPI", "ASP Isotopes", "核燃料/同位素", ["核电", "资源"]),
    ("ATKR", "Atkore", "电气基础设施", ["电力", "数据中心"]),
    ("ATMU", "Atmus Filtration", "工业设备", ["工业自动化"]),
    ("AVT", "Avnet", "电子元器件分销", ["半导体", "硬件"]),
    ("AXON", "Axon", "AI执法/视觉数据", ["AI应用", "机器视觉"]),
    ("BKSY", "BlackSky", "卫星数据/AI地理智能", ["商业航天", "AI应用"]),
    ("BL", "BlackLine", "财务自动化软件", ["AI应用", "软件"]),
    ("BOX", "Box", "企业内容AI", ["AI应用", "软件"]),
    ("CFLT", "Confluent", "实时数据流平台", ["数据", "AI应用"]),
    ("CGNX", "Cognex", "机器视觉", ["机器视觉", "机器人"]),
    ("CHKP", "Check Point", "网络安全", ["网络安全", "AI应用"]),
    ("CIEN", "Ciena", "光网络/数据中心互联", ["AI网络", "光通信"]),
    ("CLBT", "Cellebrite", "数据取证AI", ["AI应用", "网络安全"]),
    ("CMBM", "Cambium Networks", "无线网络设备", ["AI网络", "通信"]),
    ("CNXC", "Concentrix", "AI客服/外包", ["AI应用", "软件"]),
    ("COMP", "Compass", "房地产科技/AI经纪", ["AI应用", "软件"]),
    ("COUP", "Coupa Software", "企业采购AI", ["AI应用", "软件"]),
    ("COUR", "Coursera", "AI教育", ["AI教育", "AI应用"]),
    ("CPNG", "Coupang", "电商/物流科技", ["AI应用", "物流科技"]),
    ("DASH", "DoorDash", "本地生活/配送AI", ["AI应用", "物流科技"]),
    ("DBX", "Dropbox", "企业内容AI", ["AI应用", "软件"]),
    ("DOCN", "DigitalOcean", "云计算/AI开发", ["云计算", "AI应用"]),
    ("DOCU", "DocuSign", "AI合同软件", ["AI应用", "软件"]),
    ("DOMO", "Domo", "BI/数据应用", ["数据", "AI应用"]),
    ("DUOL", "Duolingo", "AI教育", ["AI教育", "AI应用"]),
    ("DV", "DoubleVerify", "广告验证AI", ["AI应用", "广告"]),
    ("DXCM", "Dexcom", "医疗传感/AI健康", ["AI医疗", "传感器"]),
    ("ENPH", "Enphase", "电力电子/能源管理", ["电力", "能源科技"]),
    ("ENVX", "Enovix", "先进电池/AI终端", ["AI终端", "电池"]),
    ("ESTC", "Elastic", "搜索/安全/AI数据", ["数据", "AI应用"]),
    ("EXTR", "Extreme Networks", "企业网络", ["AI网络", "通信"]),
    ("FIVN", "Five9", "AI客服云", ["AI应用", "软件"]),
    ("FLYW", "Flywire", "支付科技", ["金融科技", "AI应用"]),
    ("FROG", "JFrog", "DevOps/AI软件供应链", ["软件", "AI应用"]),
    ("FTNT", "Fortinet", "网络安全硬件", ["网络安全", "AI网络"]),
    ("GDDY", "GoDaddy", "AI建站/中小企业软件", ["AI应用", "软件"]),
    ("GTLB", "GitLab", "AI代码/DevOps", ["AI应用", "软件"]),
    ("GWRE", "Guidewire", "保险软件AI", ["AI应用", "金融科技"]),
    ("HCP", "HashiCorp", "云基础设施软件", ["云计算", "软件"]),
    ("HIMS", "Hims & Hers", "AI医疗/数字健康", ["AI医疗", "AI应用"]),
    ("HOOD", "Robinhood", "金融科技/AI交易体验", ["金融科技", "AI应用"]),
    ("HUBS", "HubSpot", "AI营销SaaS", ["AI应用", "软件", "广告"]),
    ("INOD", "Innodata", "AI数据服务", ["数据", "AI应用"]),
    ("INST", "Instructure", "AI教育软件", ["AI教育", "软件"]),
    ("INTA", "Intapp", "专业服务AI软件", ["AI应用", "软件"]),
    ("IRDM", "Iridium", "卫星通信", ["商业航天", "通信"]),
    ("IRTC", "iRhythm", "AI医疗监测", ["AI医疗", "传感器"]),
    ("ITRI", "Itron", "电网物联网", ["物联网", "电力"]),
    ("JAMF", "Jamf", "终端管理/企业IT", ["软件", "AI终端"]),
    ("KC", "Kingsoft Cloud", "云计算/AI云", ["云计算", "AI datacenter"]),
    ("KD", "Kyndryl", "企业IT/AI服务", ["AI应用", "云计算"]),
    ("KLIC", "Kulicke & Soffa", "先进封装设备", ["半导体设备", "先进封装"]),
    ("LASR", "nLIGHT", "工业激光/光子", ["光通信", "工业自动化"]),
    ("LAW", "CS Disco", "法律AI软件", ["AI应用", "软件"]),
    ("LIDR", "AEye", "激光雷达", ["机器视觉", "自动驾驶"]),
    ("LIF", "Life360", "位置数据/家庭AI", ["AI应用", "数据"]),
    ("LSPD", "Lightspeed", "零售SaaS/AI营销", ["AI应用", "软件"]),
    ("MANH", "Manhattan Associates", "供应链软件", ["物流科技", "AI应用"]),
    ("MBLY", "Mobileye", "自动驾驶视觉", ["自动驾驶", "机器视觉"]),
    ("MNDY", "Monday.com", "AI协作软件", ["AI应用", "软件"]),
    ("MOB", "Mobilicom", "无人系统通信", ["机器人", "通信"]),
    ("MSTR", "MicroStrategy", "数据分析/数字资产", ["数据", "AI应用"]),
    ("NCNO", "nCino", "银行SaaS/AI金融", ["金融科技", "AI应用"]),
    ("NICE", "NICE", "AI客服/合规分析", ["AI应用", "软件"]),
    ("NTNX", "Nutanix", "混合云基础设施", ["云计算", "AI datacenter"]),
    ("NVTS", "Navitas", "GaN功率半导体", ["功率器件", "半导体"]),
    ("OLO", "Olo", "餐饮SaaS/AI运营", ["AI应用", "软件"]),
    ("OSIS", "OSI Systems", "安检/机器视觉", ["机器视觉", "国防科技"]),
    ("PAYC", "Paycom", "AI人力资源软件", ["AI应用", "软件"]),
    ("PAYO", "Payoneer", "跨境支付科技", ["金融科技", "AI应用"]),
    ("PCOR", "Procore", "建筑SaaS/AI项目管理", ["AI应用", "软件"]),
    ("PD", "PagerDuty", "AI运维", ["AI应用", "软件"]),
    ("PINS", "Pinterest", "AI推荐/广告", ["AI应用", "广告"]),
    ("PRCH", "Porch", "垂直软件/数据", ["AI应用", "软件"]),
    ("PRGS", "Progress Software", "企业软件/AI应用", ["AI应用", "软件"]),
    ("PSFE", "Paysafe", "支付科技", ["金融科技", "AI应用"]),
    ("PTC", "PTC", "工业软件/数字孪生", ["工业软件", "AI应用"]),
    ("PUBM", "PubMatic", "广告科技AI", ["AI应用", "广告"]),
    ("QUBT", "Quantum Computing", "量子计算", ["量子计算"]),
    ("RDW", "Redwire", "空间基础设施", ["商业航天", "国防科技"]),
    ("REKR", "Rekor", "道路视觉AI", ["机器视觉", "AI应用"]),
    ("RPD", "Rapid7", "网络安全AI", ["网络安全", "AI应用"]),
    ("RXT", "Rackspace", "云托管/AI服务", ["云计算", "AI应用"]),
    ("S", "SentinelOne", "AI网络安全", ["网络安全", "AI应用"]),
    ("SAIL", "SailPoint", "身份安全AI", ["网络安全", "AI应用"]),
    ("SATS", "EchoStar", "卫星通信", ["商业航天", "通信"]),
    ("SE", "Sea", "电商/游戏/金融科技", ["AI应用", "游戏", "金融科技"]),
    ("SHOP", "Shopify", "AI电商SaaS", ["AI应用", "软件", "电商"]),
    ("SKYT", "SkyWater", "特色工艺代工", ["半导体", "AI芯片"]),
    ("SLAB", "Silicon Labs", "IoT芯片", ["物联网", "半导体"]),
    ("SMTC", "Semtech", "连接芯片/LoRa", ["物联网", "半导体"]),
    ("SPT", "Sprout Social", "AI社媒营销", ["AI应用", "广告"]),
    ("SPSC", "SPS Commerce", "供应链SaaS", ["物流科技", "软件"]),
    ("SQ", "Block", "金融科技/AI支付", ["金融科技", "AI应用"]),
    ("SSNC", "SS&C", "金融软件/自动化", ["金融科技", "软件"]),
    ("STEM", "Stem", "AI储能/电力调度", ["电力", "AI应用"]),
    ("TDY", "Teledyne", "传感器/机器视觉", ["机器视觉", "国防科技"]),
    ("TEAM", "Atlassian", "AI协作/DevOps", ["AI应用", "软件"]),
    ("TOST", "Toast", "餐饮SaaS/AI运营", ["AI应用", "软件"]),
    ("TRMB", "Trimble", "工业定位/数字化", ["工业软件", "物联网"]),
    ("TWLO", "Twilio", "AI通信云", ["AI应用", "通信"]),
    ("U", "Unity", "3D/AI内容工具", ["AI应用", "游戏", "内容"]),
    ("UPST", "Upstart", "AI信贷", ["金融科技", "AI应用"]),
    ("VRNS", "Varonis", "数据安全AI", ["网络安全", "数据"]),
    ("WIX", "Wix", "AI建站", ["AI应用", "软件"]),
    ("WK", "Workiva", "AI合规软件", ["AI应用", "软件"]),
    ("XMTR", "Xometry", "制造业AI平台", ["工业软件", "AI应用"]),
    ("YEXT", "Yext", "AI搜索/知识库", ["AI应用", "软件"]),
    ("YOU", "Clear Secure", "身份认证/安全", ["网络安全", "AI应用"]),
    ("ZI", "ZoomInfo", "销售数据AI", ["数据", "AI应用"]),
    ("ZS", "Zscaler", "云安全AI", ["网络安全", "云计算"]),
    ("AVAV", "AeroVironment", "无人机/国防机器人", ["机器人", "国防科技", "商业航天"]),
    ("KTOS", "Kratos Defense", "无人系统/国防AI", ["国防科技", "机器人"]),
    ("LHX", "L3Harris", "国防通信/传感器", ["国防科技", "通信", "机器视觉"]),
    ("OKTA", "Okta", "身份安全AI", ["网络安全", "AI应用"]),
    ("RBRK", "Rubrik", "数据安全/AI备份", ["网络安全", "数据"]),
    ("WDAY", "Workday", "AI人力资源软件", ["AI应用", "软件"]),
    ("VEEV", "Veeva", "生命科学云/AI医疗数据", ["AI医疗", "软件"]),
    ("HQY", "HealthEquity", "医疗金融科技", ["AI医疗", "金融科技"]),
    ("RAMP", "LiveRamp", "数据协作/广告AI", ["数据", "广告", "AI应用"]),
    ("BILL", "BILL Holdings", "中小企业AI财务", ["金融科技", "AI应用"]),
    ("AFRM", "Affirm", "AI信贷/消费金融", ["金融科技", "AI应用"]),
    ("SOFI", "SoFi", "金融科技/AI银行", ["金融科技", "AI应用"]),
    ("VERX", "Vertex", "税务自动化软件", ["AI应用", "软件"]),
    ("WOLF", "Wolfspeed", "SiC功率半导体", ["功率器件", "半导体"]),
    ("POWI", "Power Integrations", "电源芯片", ["功率器件", "AI服务器"]),
    ("DIOD", "Diodes", "分立器件/汽车电子", ["半导体", "汽车电子"]),
    ("LSCC", "Lattice Semiconductor", "FPGA/边缘AI", ["AI芯片", "FPGA", "AI终端"]),
    ("RMBS", "Rambus", "内存接口/HBM链", ["HBM", "AI芯片", "半导体"]),
    ("PI", "Impinj", "RFID/物联网芯片", ["物联网", "半导体"]),
    ("QRVO", "Qorvo", "射频芯片/连接", ["半导体", "通信"]),
    ("SWKS", "Skyworks", "射频芯片/AI终端", ["AI终端", "半导体"]),
    ("OLED", "Universal Display", "OLED材料/AI终端", ["AI终端", "材料"]),
    ("ENTG", "Entegris", "半导体材料/洁净供应链", ["半导体设备", "材料"]),
    ("MKSI", "MKS Instruments", "半导体设备子系统", ["半导体设备", "光子"]),
    ("COHU", "Cohu", "半导体测试设备", ["半导体设备", "测试设备"]),
    ("VECO", "Veeco", "半导体设备/先进封装", ["半导体设备", "先进封装"]),
    ("UCTT", "Ultra Clean", "半导体设备供应链", ["半导体设备", "制造"]),
]


def rows_to_universe(rows: list[tuple[str, str, str, list[str]]]) -> list[dict]:
    return [{"symbol": symbol, "name": name, "role": role, "themes": themes} for symbol, name, role, themes in rows]


def inferred_lens(item: dict, market_key: str) -> dict:
    themes = " ".join(item.get("themes") or [])
    role = item.get("role", "")
    text = f"{themes} {role}".lower()
    lens = {
        "bottleneck": 3,
        "upstream": 2,
        "capex": 4,
        "customer": 4,
        "smallcap": 1 if market_key in ("hk", "us") else 3,
        "financing": 6,
        "catalyst": 2,
    }
    if any(key.lower() in text for key in ["cpo", "photonics", "光模块", "光子", "inp", "激光", "ai网络"]):
        lens.update({"bottleneck": 7, "upstream": 7, "capex": 8, "catalyst": 5})
    if any(key.lower() in text for key in ["hbm", "memory", "存储", "nand", "dram"]):
        lens.update({"bottleneck": 6, "upstream": 5, "capex": 8, "catalyst": 4})
    if any(key.lower() in text for key in ["ai芯片", "gpu", "asic", "半导体", "euv", "设备", "eda", "先进封装", "测试设备"]):
        lens.update({"bottleneck": max(lens["bottleneck"], 6), "upstream": max(lens["upstream"], 5), "capex": max(lens["capex"], 8), "catalyst": max(lens["catalyst"], 4)})
    if any(key.lower() in text for key in ["ai服务器", "datacenter", "数据中心", "云计算", "neocloud", "液冷", "热管理"]):
        lens.update({"capex": max(lens["capex"], 8), "customer": max(lens["customer"], 6), "catalyst": max(lens["catalyst"], 5)})
    if any(key.lower() in text for key in ["电力", "power", "grid", "核电", "nuclear"]):
        lens.update({"bottleneck": max(lens["bottleneck"], 6), "upstream": max(lens["upstream"], 5), "capex": max(lens["capex"], 7), "catalyst": max(lens["catalyst"], 4)})
    if any(key.lower() in text for key in ["ai应用", "software", "软件", "广告", "内容", "ai医疗", "金融科技", "设计工具"]):
        lens.update({"customer": max(lens["customer"], 6), "catalyst": max(lens["catalyst"], 3)})
    if any(key.lower() in text for key in ["机器人", "自动化", "机器视觉", "人形机器人"]):
        lens.update({"bottleneck": max(lens["bottleneck"], 5), "customer": max(lens["customer"], 5), "smallcap": max(lens["smallcap"], 4), "catalyst": max(lens["catalyst"], 4)})
    if any(key.lower() in text for key in ["小堆", "量子", "evtol", "商业航天", "矿企转型", "空间计算"]):
        lens.update({"smallcap": max(lens["smallcap"], 6), "catalyst": max(lens["catalyst"], 5), "financing": min(lens["financing"], 4)})
    if item.get("symbol") in {"SIVE.ST", "AXTI", "OKLO", "SMR", "QBTS", "RGTI", "ACHR", "JOBY"}:
        lens["smallcap"] = max(lens["smallcap"], 7)
    return lens


def load_market_recall_expansion() -> dict:
    try:
        payload = json.loads(MARKET_RECALL_EXPANSION_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"market recall expansion unavailable: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("markets"), dict):
        raise ValueError("market recall expansion has an invalid schema")
    return payload


def canonical_market_symbol(symbol: str, market_key: str, expansion: dict | None = None) -> str:
    normalized = str(symbol or "").strip().upper()
    if market_key == "hk":
        match = re.fullmatch(r"0*(\d{1,5})\.HK", normalized)
        if not match:
            return normalized
        canonical = f"{int(match.group(1)):04d}.HK"
        payload = expansion or load_market_recall_expansion()
        aliases = ((payload.get("symbol_aliases") or {}).get("hk") or {})
        alias = str(aliases.get(canonical) or canonical).upper()
        alias_match = re.fullmatch(r"0*(\d{1,5})\.HK", alias)
        return f"{int(alias_match.group(1)):04d}.HK" if alias_match else alias
    if market_key == "us":
        payload = expansion or load_market_recall_expansion()
        aliases = ((payload.get("symbol_aliases") or {}).get("us") or {})
        normalized = str(aliases.get(normalized) or normalized).upper()
    return normalized


def normalize_universe_item(item: dict, market_key: str, expansion: dict | None = None) -> dict:
    normalized = dict(item)
    normalized["symbol"] = canonical_market_symbol(normalized.get("symbol") or "", market_key, expansion)
    normalized.setdefault("name", normalized["symbol"])
    normalized.setdefault("role", "")
    normalized.setdefault("themes", [])
    if not normalized.get("lens"):
        normalized["lens"] = inferred_lens(normalized, market_key)
    ensure_candidate_lineage(normalized, market_key)
    return normalized


def market_universe(market_key: str) -> list[dict]:
    """Return the legacy curated universe used only for old-snapshot compatibility.

    Production HK/US selection is performed by ``load_dynamic_market_pool``.
    Keeping this loader makes historical snapshots reproducible without letting
    the curated names silently fill a failed live discovery run.
    """
    expansion = load_market_recall_expansion()
    extras = {
        "hk": HK_BROAD_UNIVERSE + HK_AI_EXPANSION_UNIVERSE + rows_to_universe(HK_TECH_AI_EXTRA_ROWS),
        "us": US_BROAD_UNIVERSE + US_AI_EXPANSION_UNIVERSE + rows_to_universe(US_TECH_AI_EXTRA_ROWS),
    }.get(market_key, [])
    expansion_rows = ((expansion.get("markets") or {}).get(market_key) or [])
    excluded = {
        canonical_market_symbol(symbol, market_key, expansion)
        for symbol in (((expansion.get("excluded_symbols") or {}).get(market_key)) or [])
    }
    merged: dict[str, dict] = {}
    for item in SERENITY_UNIVERSES.get(market_key, []) + extras + expansion_rows:
        normalized = normalize_universe_item(item, market_key, expansion)
        symbol = normalized.get("symbol")
        if not symbol or symbol in excluded:
            continue
        if symbol in merged:
            themes = list(dict.fromkeys((merged[symbol].get("themes") or []) + (normalized.get("themes") or [])))
            merged[symbol].update({key: value for key, value in normalized.items() if value not in ("", None, [])})
            merged[symbol]["themes"] = themes
        else:
            merged[symbol] = normalized
    rows = list(merged.values())
    target = {"hk": HK_RECALL_TARGET, "us": US_RECALL_TARGET}.get(market_key)
    if target is not None and len(rows) != target:
        raise ValueError(f"{market_key} universe size {len(rows)} != target {target}")
    return rows


def opportunity_reference_metadata() -> dict:
    """Labels only: never reuse curated membership, lenses or analyst scores."""
    expansion = load_market_recall_expansion()
    result = {}
    for market_key in ("a_share", "hk", "us"):
        result[market_key] = {
            canonical_market_symbol(row["symbol"], market_key, expansion): {
                "name": row.get("name"),
                "role": row.get("role"),
                "themes": list(row.get("themes") or []),
                "source": "reference_metadata",
            }
            for row in market_universe(market_key)
        }
    return result


def prepare_opportunity_evidence(snapshot: dict, *, moment: dt.datetime | None = None) -> None:
    """Enrich a new generation only; historical reads never call providers.

    The preliminary ranking is a scan target, not a published answer. Final
    scoring runs after the official-source pass and sees its per-symbol state.
    """
    moment = moment or now_cn()
    pools = {
        market: _section_candidate_pool(section)
        for market, section in (snapshot.get("markets") or {}).items()
    }
    metadata, diagnostics = sector_metadata.enrich_sector_metadata(
        opportunity_reference_metadata(), pools, now=moment,
        cache_path=CACHE / "runtime-cache" / "sector_metadata.json",
    )
    snapshot["opportunity_metadata"] = metadata
    snapshot["sector_metadata_coverage"] = diagnostics
    snapshot["feature_cutoff_at"] = now_cn().isoformat(timespec="microseconds")
    snapshot["return_opportunities"] = return_opportunity.build_return_opportunities(
        snapshot, pools, metadata_by_market=metadata,
    )


def _dynamic_neutral_lens(market_key: str) -> dict:
    """Use one neutral prior for every dynamically discovered stock.

    The old curated rows contain hand-authored AI-chain lenses.  Reusing those
    lenses would make a dynamic pool look fair while still favoring the old
    names in the final ranking, so dynamic candidates deliberately start from
    the same prior and earn their differentiation from market/K-line inputs.
    """

    return inferred_lens({"symbol": "", "themes": [], "role": ""}, market_key)


def canonical_dynamic_market_symbol(value: str, market_key: str) -> str | None:
    raw = str(value or "").strip().upper()
    if market_key == "hk":
        match = re.fullmatch(r"0*(\d{1,5})(?:\.HK)?", raw)
        if not match:
            return None
        number = int(match.group(1))
        if not 1 <= number <= 9999:
            return None
        return f"{number:04d}.HK"
    if market_key == "us":
        normalized = raw.replace("_", "-").replace(".", "-")
        return normalized if re.fullmatch(r"[A-Z][A-Z0-9-]{0,14}", normalized) else None
    return None


def _parse_dynamic_source_timestamp(value, market_key: str) -> int | None:
    """Return an epoch only for explicit, timezone-aware provider timestamps."""

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        timestamp = int(value)
        return timestamp if timestamp > 0 else None
    text = str(value or "").strip()
    if not text:
        return None
    timezone = MARKET_SOURCE_TIMEZONES[market_key]
    parsed = None
    for pattern in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            parsed = dt.datetime.strptime(text, pattern).replace(tzinfo=timezone)
            break
        except ValueError:
            continue
    if parsed is None:
        try:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
    return int(parsed.timestamp())


@functools.lru_cache(maxsize=1)
def _xhkg_calendar():
    return xcals.get_calendar("XHKG")


def _exchange_calendar_datetime(value) -> dt.datetime | None:
    if value is None or str(value) == "NaT":
        return None
    try:
        parsed = value.to_pydatetime()
    except AttributeError:
        parsed = value
    if not isinstance(parsed, dt.datetime) or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(dt.timezone.utc)


def _hk_exchange_clock(value: dt.datetime) -> dict | None:
    """Return actual XHKG session intervals and exchange-time progress."""

    if value.tzinfo is None or value.utcoffset() is None:
        return None
    calendar = _xhkg_calendar()
    timezone = MARKET_SOURCE_TIMEZONES["hk"]
    anchor = value.astimezone(dt.timezone.utc)
    local_anchor = anchor.astimezone(timezone)
    session_date = local_anchor.date()
    session_label = session_date.isoformat()
    # Feeds sometimes report the Unix epoch for suspended securities.
    # is_session raises for dates beyond the exchange calendar's span.
    if not calendar.first_session.date() <= session_date <= calendar.last_session.date():
        return None
    if not calendar.is_session(session_label):
        return None
    session_open = _exchange_calendar_datetime(calendar.session_open(session_label))
    session_close = _exchange_calendar_datetime(calendar.session_close(session_label))
    break_start = _exchange_calendar_datetime(calendar.session_break_start(session_label))
    break_end = _exchange_calendar_datetime(calendar.session_break_end(session_label))
    if session_open is None or session_close is None or session_close <= session_open:
        return None
    if (
        break_start is not None
        and break_end is not None
        and session_open < break_start < break_end < session_close
    ):
        intervals = ((session_open, break_start), (break_end, session_close))
    else:
        break_start = None
        break_end = None
        intervals = ((session_open, session_close),)
    total_seconds = sum((end - start).total_seconds() for start, end in intervals)
    if total_seconds <= 0:
        return None
    elapsed_seconds = sum(
        max(0.0, (min(anchor, end) - start).total_seconds())
        for start, end in intervals
        if anchor > start
    )
    progress = min(1.0, max(0.0, elapsed_seconds / total_seconds))
    phase = quote_session_phase("hk", value)
    freshness_reference = anchor
    if phase == "break":
        freshness_reference = _exchange_calendar_datetime(calendar.previous_minute(anchor))
        if freshness_reference is None:
            return None
    return {
        "session_date": session_date,
        "phase": phase,
        "session_open": session_open,
        "break_start": break_start,
        "break_end": break_end,
        "session_close": session_close,
        "total_seconds": total_seconds,
        "elapsed_seconds": elapsed_seconds,
        "progress": progress,
        "freshness_reference": freshness_reference,
    }


def _iso_in_hk(value: dt.datetime | None) -> str | None:
    return (
        value.astimezone(MARKET_SOURCE_TIMEZONES["hk"]).isoformat(timespec="seconds")
        if value is not None
        else None
    )


def _hk_intraday_liquidity_policy(source_timestamp, observed_at: str) -> dict:
    """Build the point-in-time HK amount gate from the actual XHKG session."""

    result = {
        "liquidity_policy_version": HK_INTRADAY_LIQUIDITY_POLICY_VERSION,
        "liquidity_standard_amount_threshold": HK_STANDARD_MIN_AMOUNT_HKD,
        "liquidity_amount_threshold": HK_STANDARD_MIN_AMOUNT_HKD,
        "liquidity_session_progress": None,
        "liquidity_gate_progress": None,
        "liquidity_data_progress": None,
        "liquidity_gate_elapsed_minutes": None,
        "liquidity_data_elapsed_minutes": None,
        "liquidity_session_total_minutes": None,
        "liquidity_reference_at": observed_at,
        "liquidity_freshness_reference_at": None,
        "liquidity_source_effective_at": None,
        "liquidity_source_age_seconds": None,
        "liquidity_source_age_minutes": None,
        "liquidity_source_wall_age_minutes": None,
        "liquidity_source_phase": "unknown",
        "liquidity_gate_phase": "unknown",
        "liquidity_session_open_at": None,
        "liquidity_session_break_start_at": None,
        "liquidity_session_break_end_at": None,
        "liquidity_session_close_at": None,
        "liquidity_intraday_scaling_eligible": False,
    }
    timestamp = _parse_dynamic_source_timestamp(source_timestamp, "hk")
    if timestamp is None:
        return result
    try:
        reference = dt.datetime.fromisoformat(str(observed_at).replace("Z", "+00:00"))
        source = dt.datetime.fromtimestamp(timestamp, dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return result
    if reference.tzinfo is None or reference.utcoffset() is None:
        return result
    gate_clock = _hk_exchange_clock(reference)
    source_clock = _hk_exchange_clock(source)
    if gate_clock is None:
        return result
    gate_progress = round(safe_float(gate_clock["progress"]), 6)
    data_progress = (
        round(safe_float(source_clock["progress"]), 6) if source_clock is not None else None
    )
    freshness_reference = gate_clock["freshness_reference"]
    source_effective = (
        source_clock["freshness_reference"]
        if source_clock is not None
        else source.astimezone(dt.timezone.utc)
    )
    age = freshness_reference - source_effective
    wall_age = reference.astimezone(dt.timezone.utc) - source.astimezone(dt.timezone.utc)
    threshold = max(
        HK_INTRADAY_MIN_AMOUNT_HKD,
        round(HK_STANDARD_MIN_AMOUNT_HKD * gate_progress),
    )
    timezone = MARKET_SOURCE_TIMEZONES["hk"]
    source_local_date = source.astimezone(timezone).date()
    source_phase = str((source_clock or {}).get("phase") or "closed")
    policy_eligible = bool(
        gate_clock["phase"] in {"regular", "break"}
        and source_phase in {"pre", "regular", "break"}
        and expected_quote_session("hk", reference) == gate_clock["session_date"]
        and source_local_date == gate_clock["session_date"]
        and wall_age >= -DYNAMIC_MARKET_MAX_SOURCE_FUTURE_SKEW
        and age >= -DYNAMIC_MARKET_MAX_SOURCE_FUTURE_SKEW
        and age <= DYNAMIC_MARKET_MAX_REGULAR_SOURCE_AGE
        and threshold < HK_STANDARD_MIN_AMOUNT_HKD
    )
    result.update(
        {
            "liquidity_amount_threshold": threshold,
            "liquidity_session_progress": gate_progress,
            "liquidity_gate_progress": gate_progress,
            "liquidity_data_progress": data_progress,
            "liquidity_gate_elapsed_minutes": round(gate_clock["elapsed_seconds"] / 60, 6),
            "liquidity_data_elapsed_minutes": (
                round(source_clock["elapsed_seconds"] / 60, 6) if source_clock is not None else None
            ),
            "liquidity_session_total_minutes": round(gate_clock["total_seconds"] / 60, 6),
            "liquidity_freshness_reference_at": _iso_in_hk(freshness_reference),
            "liquidity_source_effective_at": _iso_in_hk(source_effective),
            "liquidity_source_age_seconds": round(age.total_seconds(), 6),
            "liquidity_source_age_minutes": round(age.total_seconds() / 60, 2),
            "liquidity_source_wall_age_minutes": round(wall_age.total_seconds() / 60, 2),
            "liquidity_source_phase": source_phase,
            "liquidity_gate_phase": gate_clock["phase"],
            "liquidity_session_open_at": _iso_in_hk(gate_clock["session_open"]),
            "liquidity_session_break_start_at": _iso_in_hk(gate_clock["break_start"]),
            "liquidity_session_break_end_at": _iso_in_hk(gate_clock["break_end"]),
            "liquidity_session_close_at": _iso_in_hk(gate_clock["session_close"]),
            "liquidity_intraday_scaling_eligible": policy_eligible,
        }
    )
    return result


def _dynamic_source_time_coverage(
    candidates: list[dict], market_key: str, *, as_of: dt.datetime | None = None
) -> dict:
    """Measure selected-name source freshness, not merely the newest raw row."""

    anchor = (as_of or now_cn()).astimezone(CN_TZ)
    expected_session = expected_quote_session(market_key, anchor)
    phase = quote_session_phase(market_key, anchor)
    anchor_utc = anchor.astimezone(dt.timezone.utc)
    gate_effective = anchor_utc
    if market_key == "hk":
        gate_clock = _hk_exchange_clock(anchor)
        if gate_clock is not None:
            gate_effective = gate_clock["freshness_reference"]
    source_timestamps: list[int] = []
    source_effective_timestamps: list[int] = []
    fresh_symbols: list[str] = []
    stale_symbols: list[str] = []
    for candidate in candidates:
        metrics = candidate.get("recall_metrics") or {}
        timestamp = _parse_dynamic_source_timestamp(metrics.get("source_timestamp"), market_key)
        symbol = str(candidate.get("symbol") or "")
        if timestamp is None:
            stale_symbols.append(symbol)
            continue
        try:
            source_moment = dt.datetime.fromtimestamp(timestamp, dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            stale_symbols.append(symbol)
            continue
        source_timestamps.append(timestamp)
        source_session = source_moment.astimezone(MARKET_SOURCE_TIMEZONES[market_key]).date()
        source_effective = source_moment
        source_phase_fresh = True
        if market_key == "hk":
            source_clock = _hk_exchange_clock(source_moment)
            if source_clock is not None:
                source_effective = source_clock["freshness_reference"]
                if phase in {"regular", "break"}:
                    source_phase_fresh = source_clock["phase"] in {"pre", "regular", "break"}
        source_effective_timestamps.append(int(source_effective.timestamp()))
        age = gate_effective - source_effective
        wall_age = anchor_utc - source_moment
        session_fresh = source_session == expected_session
        clock_fresh = bool(
            source_phase_fresh
            and wall_age >= -DYNAMIC_MARKET_MAX_SOURCE_FUTURE_SKEW
            and age >= -DYNAMIC_MARKET_MAX_SOURCE_FUTURE_SKEW
        )
        if phase in {"regular", "break"}:
            clock_fresh = clock_fresh and age <= DYNAMIC_MARKET_MAX_REGULAR_SOURCE_AGE
        if session_fresh and clock_fresh:
            fresh_symbols.append(symbol)
        else:
            stale_symbols.append(symbol)
    selected_count = len(candidates)
    source_time_count = len(source_timestamps)
    fresh_count = len(fresh_symbols)
    return {
        "discovery_freshness_as_of": anchor.isoformat(timespec="seconds"),
        "discovery_freshness_reference_at": (
            gate_effective.astimezone(MARKET_SOURCE_TIMEZONES[market_key]).isoformat(
                timespec="seconds"
            )
        ),
        "discovery_expected_session": expected_session.isoformat(),
        "discovery_session_phase": phase,
        "selected_source_time_count": source_time_count,
        "selected_source_time_coverage": round(source_time_count / selected_count, 4) if selected_count else 0.0,
        "selected_source_fresh_count": fresh_count,
        "selected_source_fresh_coverage": round(fresh_count / selected_count, 4) if selected_count else 0.0,
        "selected_source_stale_symbols": stale_symbols,
        "discovery_source_as_of": (
            dt.datetime.fromtimestamp(max(source_timestamps), dt.timezone.utc)
            .astimezone(CN_TZ)
            .isoformat(timespec="seconds")
            if source_timestamps
            else None
        ),
        "discovery_source_effective_as_of": (
            dt.datetime.fromtimestamp(max(source_effective_timestamps), dt.timezone.utc)
            .astimezone(CN_TZ)
            .isoformat(timespec="seconds")
            if source_effective_timestamps
            else None
        ),
    }


def _blocked_dynamic_security_name(name: str, market_key: str) -> bool:
    return security_identity.blocked_security_name(name, market_key)


@functools.lru_cache(maxsize=2)
def _us_security_directory(day: str) -> dict[str, list[dict]]:
    """One exchange directory request per generation day; failure stays unknown."""
    session = requests.Session()
    session.trust_env = False
    response = None
    try:
        deadline = time.monotonic() + 15
        response = session.get(
            security_identity.DIRECTORY_URL, headers={"User-Agent": UA},
            timeout=(3, 6), stream=True,
        )
        response.raise_for_status()
        body = bytearray()
        while len(body) < 3_000_000:
            if time.monotonic() > deadline:
                return {}
            chunk = response.raw.read(min(65536, 3_000_000 - len(body)), decode_content=True)
            if not chunk:
                break
            body.extend(chunk)
        if len(body) >= 3_000_000:
            return {}
        text = body.decode("utf-8")
        if "File Creation Time:" not in text:
            return {}
        return security_identity.parse_nasdaq_directory(
            text, retrieved_at=now_cn().isoformat(timespec="seconds")
        )
    except Exception:
        return {}
    finally:
        if response is not None:
            response.close()
        session.close()


def _attach_security_directory(rows: list[dict], directory: dict) -> list[dict]:
    for row in rows:
        symbol = str(row.get("symbol") or "").upper()
        if symbol in directory:
            row["security_type_evidence"] = list(directory[symbol])
        row["security_classification"] = security_identity.assess_security(row, "us")
    return rows


def _listing_history_eligibility(candidate: dict, market_key: str) -> dict:
    """Use the provider's explicit listing date, not response length, for IPO age."""
    metrics = candidate.get("recall_metrics") or {}
    raw = str(metrics.get("listing_date") or "")
    observed = candidate.get("observed_at")
    result = {"status": "UNKNOWN", "listing_date": None, "available_sessions": None, "minimum_sessions": 32}
    try:
        listing = dt.datetime.strptime(raw, "%Y%m%d").date() if re.fullmatch(r"\d{8}", raw) else dt.date.fromisoformat(raw)
        anchor = dt.datetime.fromisoformat(str(observed))
        if anchor.tzinfo is None:
            return result
        expected = expected_quote_session(market_key, anchor)
        # Old listings need no expensive multi-decade calendar enumeration.
        count = len(session_dates(market_key, listing, expected)) if 0 <= (expected - listing).days <= 120 else 32 if listing < expected else 0
        source = metrics.get("listing_date_source") or candidate.get("source")
        return {
            **result,
            "status": "INSUFFICIENT_HISTORY" if count < 32 else "ELIGIBLE",
            "listing_date": listing.isoformat(),
            "available_sessions": count,
            "source": source,
            "source_field": "f26",
            "source_url": EASTMONEY_BACKUP_URL if source == f"eastmoney_push2_{market_key}_market" else EASTMONEY_DELAYED_URL,
        }
    except (ValueError, TypeError, OverflowError):
        return result


def _dynamic_hk_candidate(item: dict, query_route: str, observed_at: str) -> tuple[dict | None, str | None]:
    symbol = canonical_dynamic_market_symbol(item.get("symbol") or "", "hk")
    if not symbol:
        return None, "invalid_symbol"
    name = str(item.get("name") or item.get("engname") or "").strip()
    if not name or _blocked_dynamic_security_name(name, "hk"):
        return None, "security_type"
    price = safe_float(item.get("lasttrade"))
    volume = safe_float(item.get("volume"))
    amount = safe_float(item.get("amount"))
    market_cap = safe_float(item.get("market_cap"))
    turnover_pct = nullable_float(item.get("turnover_pct"))
    volume_ratio = nullable_float(item.get("volume_ratio"))
    change_pct = safe_float(item.get("changepercent"))
    source_timestamp = _parse_dynamic_source_timestamp(item.get("ticktime"), "hk")
    liquidity_policy = _hk_intraday_liquidity_policy(source_timestamp, observed_at)
    standard_liquidity = amount >= HK_STANDARD_MIN_AMOUNT_HKD
    intraday_liquidity = bool(
        liquidity_policy["liquidity_intraday_scaling_eligible"]
        and amount >= safe_float(liquidity_policy["liquidity_amount_threshold"])
        and market_cap >= HK_INTRADAY_MIN_MARKET_CAP_HKD
    )
    if price < 0.5 or volume <= 0 or not (standard_liquidity or intraday_liquidity):
        return None, "liquidity"
    if change_pct < -12 or change_pct > 15:
        return None, "extreme_move"
    pe = nullable_float(item.get("pe_ratio"))
    routes = ["liquidity", query_route]
    liquidity_admission = "observed_amount" if standard_liquidity else "intraday_scaled"
    if liquidity_admission == "intraday_scaled":
        routes.append("intraday_liquidity_completion")
    if 0.5 <= change_pct <= 8.5:
        routes.append("momentum")
    if -8 <= change_pct < 0.5:
        routes.append("pullback")
    if query_route == "activity":
        routes.append("activity")
    if amount >= 50_000_000 and pe is not None and 0 < pe <= 45:
        routes.append("quality")
    data_progress = safe_float(liquidity_policy.get("liquidity_data_progress"))
    source_phase = str(liquidity_policy.get("liquidity_source_phase") or "unknown")
    projection_allowed = bool(
        liquidity_policy["liquidity_intraday_scaling_eligible"]
        and source_phase in {"regular", "break"}
        and data_progress > 0
    )
    projection_basis = (
        "source_trading_progress"
        if projection_allowed
        else "pre_no_linear_projection"
        if source_phase == "pre"
        else "unavailable"
    )
    metrics = {
        "price": round(price, 4),
        "change_pct": round(change_pct, 4),
        "volume": round(volume, 2),
        "amount": round(amount, 2),
        "amount_currency": "HKD",
        "market_cap": round(market_cap, 2) if market_cap > 0 else None,
        "pe": pe,
        "turnover_pct": turnover_pct,
        "volume_ratio": volume_ratio,
        "source_ticktime": item.get("ticktime") or None,
        "source_timestamp": source_timestamp,
        "liquidity_admission": liquidity_admission,
        **liquidity_policy,
        "liquidity_projection_basis": projection_basis,
        "projected_full_session_amount": (
            round(amount / data_progress, 2) if projection_allowed else None
        ),
    }
    if market_cap > 0:
        metrics.update(
            {
                "market_cap_currency": "HKD",
                "market_cap_kind": "total",
                "market_cap_source_field": "market_cap",
            }
        )
    return {
        "symbol": symbol,
        "name": name,
        "role": "动态市场横截面普通股",
        "themes": [],
        "lens": _dynamic_neutral_lens("hk"),
        "lens_confidence": "neutral_no_point_in_time_fundamentals",
        "metadata_origin": "dynamic_market_source",
        "source_category": None,
        "market_segment": "gem" if 8000 <= int(symbol.split(".")[0]) <= 8999 else "main_board",
        "source": "sina_hk_market",
        "reason": "港股公开市场榜单按当日成交与价格行为动态召回",
        "recall_routes": list(dict.fromkeys(routes)),
        "observed_at": observed_at,
        "recall_metrics": metrics,
        "candidate_lineage": {"universe_origin": DYNAMIC_MARKET_ORIGIN},
    }, None


def _dynamic_us_candidate(item: dict, query_route: str, observed_at: str) -> tuple[dict | None, str | None]:
    symbol = canonical_dynamic_market_symbol(item.get("symbol") or "", "us")
    if not symbol:
        return None, "invalid_symbol"
    market = str(item.get("market") or "").strip().upper()
    if market not in {"NASDAQ", "NYSE", "AMEX"}:
        return None, "unsupported_exchange"
    english_name = str(item.get("name") or "").strip()
    chinese_name = str(item.get("cname") or "").strip()
    category = str(item.get("category") or "").strip()
    if not english_name and not chinese_name:
        return None, "missing_name"
    if (
        _blocked_dynamic_security_name(f"{english_name} {chinese_name}", "us")
        or _blocked_dynamic_security_name(category, "us")
    ):
        return None, "security_type"
    price = safe_float(item.get("price"))
    volume = safe_float(item.get("volume"))
    amount = price * volume
    market_cap = safe_float(item.get("mktcap"))
    change_pct = safe_float(item.get("chg"))
    if price < 2 or volume <= 0 or amount < 10_000_000 or market_cap < 100_000_000:
        return None, "liquidity"
    if change_pct < -12 or change_pct > 15:
        return None, "extreme_move"
    routes = ["liquidity", query_route]
    if 0.5 <= change_pct <= 12:
        routes.append("momentum")
    if -8 <= change_pct < 0.5:
        routes.append("pullback")
    if query_route == "activity":
        routes.append("activity")
    if market_cap >= 2_000_000_000:
        routes.append("quality")
    metrics = {
        "price": round(price, 4),
        "change_pct": round(change_pct, 4),
        "volume": round(volume, 2),
        "amount": round(amount, 2),
        "amount_currency": "USD",
        "market_cap": round(market_cap, 2),
        "pe": nullable_float(item.get("pe")),
        "exchange": market,
        "source_ticktime": item.get("ticktime") or item.get("trade_time") or None,
        "source_timestamp": _parse_dynamic_source_timestamp(
            item.get("ticktime") or item.get("trade_time") or item.get("datetime"), "us"
        ),
    }
    return {
        "symbol": symbol,
        "name": chinese_name or english_name or symbol,
        "english_name": english_name or None,
        "role": "动态市场横截面普通股",
        "themes": [],
        "lens": _dynamic_neutral_lens("us"),
        "lens_confidence": "neutral_no_point_in_time_fundamentals",
        "metadata_origin": "dynamic_market_source",
        "source_category": category or None,
        "market_segment": market.lower(),
        "source": "sina_us_market",
        "reason": "美股公开市场榜单按当日市值、成交与价格行为动态召回",
        "recall_routes": list(dict.fromkeys(routes)),
        "observed_at": observed_at,
        "recall_metrics": metrics,
        "candidate_lineage": {"universe_origin": DYNAMIC_MARKET_ORIGIN},
    }, None


def _tencent_hk_scan_quotes(raw: str, codes: set[str], observed_at: str) -> list[dict]:
    """Only admit complete Tencent quotes for symbols in the current Sina rankings."""
    candidates = []
    for line in raw.split(";"):
        key, _, payload = line.strip().partition('="')
        fields = payload.rstrip('"').split("~")
        if len(fields) <= 75 or fields[0] != "100":
            continue
        code = fields[2]
        if code not in codes or key != "v_hk" + code or fields[63] != "GP" or fields[75] != "HKD":
            continue
        # Tencent HK field 45 is total market cap in HKD 100 millions,
        # rounded to 4 decimals. Field 44 is float cap, never a substitute.
        cap = (nullable_float(fields[45]) or 0) * 100_000_000
        shares = nullable_float(fields[69]) or 0
        price = nullable_float(fields[3]) or 0
        if not (shares > 0 and cap > 0 and math.isclose(price * shares, cap, rel_tol=0, abs_tol=5_000.01)):
            continue
        if any(nullable_float(fields[i]) is None for i in (32, 36, 37)):
            continue
        item = {
            "symbol": code, "name": fields[1], "lasttrade": price,
            "volume": fields[36], "amount": fields[37], "changepercent": fields[32],
            "ticktime": fields[30], "market_cap": cap, "pe_ratio": fields[39],
        }
        candidate, _ = _dynamic_hk_candidate(item, "liquidity", observed_at)
        if not candidate or not candidate["recall_metrics"]["liquidity_intraday_scaling_eligible"]:
            continue
        candidate["source"] = "tencent_hk_market"
        candidate["sources"] = ["sina_hk_market", "tencent_hk_market"]
        candidate["reason"] = "新浪港股榜单内证券，按腾讯港币行情及总股本复核"
        candidate["recall_metrics"].update({
            "market_cap_source_field": "qt[45]",
            "total_shares": shares,
            "market_cap_hundred_million_hkd": safe_float(fields[45]),
        })
        candidates.append(candidate)
    return candidates


def _recover_hk_intraday_quotes(codes: list[str]) -> tuple[list[dict], int]:
    # At most six batches, two waves, no unbounded retries.
    def fetch(batch: list[str]) -> list[dict]:
        response = market_data_get_with_retry(
            "https://qt.gtimg.cn/q=" + ",".join("hk" + code for code in batch),
            headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"},
            timeout=(2, 4), retry_attempts=1,
        )
        return _tencent_hk_scan_quotes(
            response.content.decode("gbk", "replace"), set(batch), now_cn().isoformat(timespec="seconds")
        )

    rows = []
    completed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
        for future in [executor.submit(fetch, codes[i:i + 60]) for i in range(0, len(codes), 60)]:
            try:
                rows.extend(future.result())
                completed += 1
            except (OSError, ValueError, requests.RequestException):
                continue
    return rows, completed


def _fetch_sina_hk_dynamic_rows() -> tuple[list[dict], dict]:
    url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHKStockData"
    count_url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHKStockCount"
    queries = (
        ("liquidity", "amount", "0"),
        ("activity", "volume", "0"),
        ("momentum", "changepercent", "0"),
        ("pullback", "changepercent", "1"),
    )
    jobs = [(route, sort, asc, page) for route, sort, asc in queries for page in range(1, 6)]
    observed_at = now_cn().isoformat(timespec="seconds")
    reported_total = None
    try:
        count_response = market_data_get_with_retry(
            count_url,
            params={"node": "qbgg_hk"},
            headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/"},
            timeout=12,
        )
        reported_total = int(count_response.json())
    except (OSError, ValueError, TypeError, requests.RequestException):
        reported_total = None

    raw_rows: list[tuple[dict, str]] = []
    completed = 0
    page_signatures: dict[str, dict[int, tuple[str, ...]]] = {}

    def fetch(job: tuple[str, str, str, int]) -> tuple[str, int, list[dict]]:
        route, sort, asc, page = job
        response = market_data_get_with_retry(
            url,
            params={"page": page, "num": 100, "sort": sort, "asc": asc, "node": "qbgg_hk"},
            headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/"},
            timeout=15,
        )
        payload = response.json()
        if not isinstance(payload, list) or len(payload) < 50:
            raise ValueError("Sina HK ranking response is not a list")
        return route, page, payload

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        futures = {executor.submit(fetch, job): job for job in jobs}
        for future in concurrent.futures.as_completed(futures):
            try:
                route, page, payload = future.result()
            except Exception:
                continue
            completed += 1
            page_signatures.setdefault(route, {})[page] = tuple(
                str(item.get("symbol") or "") for item in payload if isinstance(item, dict)
            )
            raw_rows.extend((item, route) for item in payload if isinstance(item, dict))

    raw_rows.sort(key=lambda pair: (str(pair[0].get("symbol") or ""), pair[1]))
    rows: list[dict] = []
    missing_cap: dict[str, float] = {}
    excluded: dict[str, int] = {}
    for item, route in raw_rows:
        candidate, reason = _dynamic_hk_candidate(item, route, observed_at)
        if candidate:
            rows.append(candidate)
        elif reason:
            excluded[reason] = excluded.get(reason, 0) + 1
            if reason == "liquidity" and not safe_float(item.get("market_cap")):
                code, amount = str(item.get("symbol") or ""), safe_float(item.get("amount"))
                if (re.fullmatch(r"0\d{4}", code) and HK_INTRADAY_MIN_AMOUNT_HKD <= amount < HK_STANDARD_MIN_AMOUNT_HKD
                        and _hk_intraday_liquidity_policy(item.get("ticktime"), observed_at)["liquidity_intraday_scaling_eligible"]):
                    missing_cap[code] = max(amount, missing_cap.get(code, 0))

    # During early trading Sina often omits total capitalisation. Never attach
    # an unrelated cap or a new clock to the old quote. Reprice the whole row.
    existing = {row["symbol"] for row in rows}
    if missing_cap:
        existing.difference_update(_dynamic_source_time_coverage(rows, "hk")["selected_source_stale_symbols"])
    batches = completed_batches = added = 0
    if len(existing) < DYNAMIC_MARKET_MIN_ELIGIBLE["hk"] and missing_cap:
        codes = sorted(
            (code for code in missing_cap if canonical_dynamic_market_symbol(code, "hk") not in existing),
            key=lambda code: (-missing_cap[code], code),
        )[:360]
        batches = math.ceil(len(codes) / 60)
        recovered, completed_batches = _recover_hk_intraday_quotes(codes)
        rows.extend(recovered)
        added = len({row["symbol"] for row in recovered})
    return rows, {
        "discovery_source": "Sina Finance HK public market rankings" + (" + Tencent HK quotes" if batches else ""),
        "hk_quote_batches_requested": batches,
        "hk_quote_batches_completed": completed_batches,
        "hk_quote_recovered_symbols": added,
        "discovery_retrieved_at": observed_at,
        "discovery_source_as_of": None,
        "discovery_reported_total": reported_total,
        "discovery_requested_pages": len(jobs),
        "discovery_completed_pages": completed,
        "discovery_pagination_complete": (
            completed == len(jobs) and completed_batches == batches
            and _dynamic_page_signatures_are_unique(page_signatures)
        ),
        "discovery_page_signatures_unique": _dynamic_page_signatures_are_unique(page_signatures),
        "raw_discovery_size": len(raw_rows),
        "excluded_counts": excluded,
    }


def _parse_sina_us_jsonp(raw: str) -> dict:
    start = str(raw or "").find("{")
    end = str(raw or "").rfind(")")
    if start < 0 or end <= start:
        raise ValueError("Sina US JSONP wrapper is invalid")
    payload = json.loads(raw[start:end])
    if not isinstance(payload, dict):
        raise ValueError("Sina US ranking payload is invalid")
    return payload


def _dynamic_page_signatures_are_unique(signatures: dict[str, dict[int, tuple[str, ...]]]) -> bool:
    return all(
        len(pages) == len(set(pages.values()))
        for pages in signatures.values()
    )


def _tencent_us_scan_quotes(raw: str, requested: set[str], observed_at: str) -> dict[str, dict]:
    """Use a complete USD print, including its own New York trading clock."""
    quotes = {}
    for line in raw.split(";"):
        key, _, payload = line.strip().partition('="')
        f = payload.rstrip('"').split("~")
        if len(f) <= 62 or f[0] != "200" or f[35] != "USD" or f[56] != "GP":
            continue
        symbol, _, exchange = f[2].rpartition(".")
        market = {"OQ": "NASDAQ", "N": "NYSE", "A": "AMEX"}.get(exchange)
        if not market or symbol not in requested or key != "v_us" + symbol:
            continue
        timestamp = _parse_dynamic_source_timestamp(f[30], "us")
        if not timestamp or not 946684800 <= timestamp < 4133980800:  # 2000–2100 UTC
            continue
        if any(nullable_float(f[i]) is None for i in (3, 32, 36, 37, 45, 62)):
            continue
        price, shares = float(f[3]), float(f[62])
        cap = float(f[45]) * 100_000_000
        # Field 45 is total market cap in USD 100 millions, not float cap.
        # Allow for the quoted price's rounding, never a different currency.
        if min(price, shares, cap, float(f[37])) <= 0 or not math.isclose(
            price * shares, cap, rel_tol=0.005, abs_tol=5_000
        ):
            continue
        quotes[symbol] = {
            "symbol": symbol, "market": market, "price": price, "chg": f[32],
            "volume": f[36], "mktcap": cap, "ticktime": timestamp, "pe": f[39],
            "observed_at": observed_at, "total_shares": shares,
        }
    return quotes


def _us_ranking_quotes(codes: list[str]) -> tuple[dict[str, dict], int]:
    def fetch(batch):
        response = market_data_get_with_retry(
            "https://qt.gtimg.cn/q=" + ",".join("us" + symbol for symbol in batch),
            headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"},
            timeout=(3, 6), retry_attempts=1,
        )
        return _tencent_us_scan_quotes(
            response.content.decode("gbk", "replace"), set(batch), now_cn().isoformat(timespec="seconds")
        )

    quotes = {}
    completed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        for future in [executor.submit(fetch, codes[i:i + 60]) for i in range(0, len(codes), 60)]:
            try:
                batch = future.result()
            except (OSError, ValueError, requests.RequestException):
                continue
            if batch:
                quotes.update(batch)
                completed += 1
    return quotes, completed


def _fetch_sina_us_dynamic_rows() -> tuple[list[dict], dict]:
    url = "https://stock.finance.sina.com.cn/usstock/api/jsonp.php/IO.XSRV2.CallbackList['xuangu']/US_CategoryService.getList"
    queries = (("quality", "mktcap"), ("activity", "volume"), ("momentum", "chg"))
    # The service caps each page at 20. The first 15 pages per route
    # overlap heavily and leave too few liquid names near the US open.
    jobs = [(route, sort, page) for route, sort in queries
            for page in range(1, 16 if route == "momentum" else 31)]
    observed_at = now_cn().isoformat(timespec="seconds")
    raw_rows: list[tuple[dict, str]] = []
    completed = 0
    reported_totals: list[int] = []
    page_signatures: dict[str, dict[int, tuple[str, ...]]] = {}

    def fetch(job: tuple[str, str, int]) -> tuple[str, int, dict]:
        route, sort, page = job
        response = market_data_get_with_retry(
            url,
            params={"page": page, "num": 20, "sort": sort, "asc": 0, "market": "", "id": ""},
            headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/"},
            timeout=(3, 6), retry_attempts=2,
        )
        payload = _parse_sina_us_jsonp(response.text)
        if len(payload.get("data") or []) < 20:
            raise ValueError("Sina US ranking page is unexpectedly short")
        return route, page, payload

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = {executor.submit(fetch, job): job for job in jobs}
        for future in concurrent.futures.as_completed(futures):
            try:
                route, page, payload = future.result()
            except Exception:
                continue
            completed += 1
            try:
                reported_totals.append(int(payload.get("count")))
            except (TypeError, ValueError):
                pass
            page_rows = [item for item in (payload.get("data") or []) if isinstance(item, dict)]
            page_signatures.setdefault(route, {})[page] = tuple(
                str(item.get("symbol") or "") for item in page_rows
            )
            raw_rows.extend((item, route) for item in page_rows)

    raw_rows.sort(key=lambda pair: (str(pair[0].get("symbol") or ""), pair[1]))
    # Rankings provide membership, often with no trade timestamp. Verify
    # each symbol independently, using a single provider for all live fields.
    codes = list(dict.fromkeys(
        str(item.get("symbol") or "").upper() for item, _ in raw_rows
        if re.fullmatch(r"[A-Z][A-Z0-9]{0,9}", str(item.get("symbol") or "").upper())
    ))
    quotes, batches = _us_ranking_quotes(codes)
    rows: list[dict] = []
    excluded: dict[str, int] = {}
    for item, route in raw_rows:
        quote = quotes.get(str(item.get("symbol") or "").upper())
        if quote and quote["market"] != str(item.get("market") or "").strip().upper():
            excluded["exchange_mismatch"] = excluded.get("exchange_mismatch", 0) + 1
            continue
        if quote:
            item = {**{key: item.get(key) for key in ("name", "cname", "category")}, **quote}
        candidate, reason = _dynamic_us_candidate(item, route, quote["observed_at"] if quote else observed_at)
        if candidate:
            if quote:
                candidate["source"] = "tencent_us_market"
                candidate["sources"] = ["sina_us_market", "tencent_us_market"]
                candidate["reason"] = "新浪美股榜单内证券，按腾讯美元行情及总股本复核"
                candidate["recall_metrics"].update({
                    "market_cap_source_field": "qt[45]", "market_cap_currency": "USD",
                    "total_shares": quote["total_shares"],
                })
            rows.append(candidate)
        elif reason:
            excluded[reason] = excluded.get(reason, 0) + 1
    return rows, {
        "discovery_source": "Sina Finance US public market rankings" + (" + Tencent USD quotes" if quotes else ""),
        "us_quote_batches_requested": (len(codes) + 59) // 60,
        "us_quote_batches_completed": batches,
        "us_quote_recovered_symbols": len(quotes),
        "discovery_scan_scope": "bounded_route_pages",
        "discovery_full_exchange_scan": False,
        "discovery_page_scope": {route: sorted(pages) for route, pages in page_signatures.items()},
        "discovery_retrieved_at": observed_at,
        "discovery_source_as_of": None,
        "discovery_reported_total": max(reported_totals) if reported_totals else None,
        "discovery_requested_pages": len(jobs),
        "discovery_completed_pages": completed,
        "discovery_pagination_complete": bool(
            completed == len(jobs)
            and _dynamic_page_signatures_are_unique(page_signatures)
            and len(set(reported_totals)) <= 1
        ),
        "discovery_page_signatures_unique": _dynamic_page_signatures_are_unique(page_signatures),
        "discovery_reported_totals_consistent": len(set(reported_totals)) <= 1,
        "raw_discovery_size": len(raw_rows),
        "excluded_counts": excluded,
    }


def _eastmoney_dynamic_candidate(
    item: dict, route: str, market_key: str, observed_at: str
) -> tuple[dict | None, str | None, int | None]:
    """Normalize one Eastmoney cross-section row without losing its source clock."""
    observed_at = item.get("_retrieved_at") or observed_at
    raw_timestamp = nullable_float(item.get("f124"))
    if raw_timestamp is None:
        return None, "invalid_source_timestamp", None
    try:
        timestamp = int(raw_timestamp)
        source_moment = dt.datetime.fromtimestamp(timestamp, dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None, "invalid_source_timestamp", None
    if timestamp <= 0 or not 2000 <= source_moment.year <= 2100:
        return None, "invalid_source_timestamp", None
    if market_key == "hk":
        if str(item.get("f13")) != "128":
            return None, "invalid_hk_market", timestamp
        normalized = {
            "symbol": item.get("f12"),
            "name": item.get("f14"),
            "lasttrade": item.get("f2"),
            "volume": item.get("f5"),
            "amount": item.get("f6"),
            "changepercent": item.get("f3"),
            "pe_ratio": item.get("f9"),
            "market_cap": item.get("f20"),
            "turnover_pct": item.get("f8"),
            "volume_ratio": item.get("f10"),
            "ticktime": timestamp,
        }
        candidate, reason = _dynamic_hk_candidate(normalized, route, observed_at)
    else:
        market_names = {105: "NASDAQ", 106: "NYSE", 107: "AMEX"}
        normalized = {
            "symbol": item.get("f12"),
            "name": item.get("f14"),
            "cname": item.get("f14"),
            "category": "",
            "price": item.get("f2"),
            "volume": item.get("f5"),
            "mktcap": item.get("f20"),
            "chg": item.get("f3"),
            "pe": item.get("f9"),
            "market": market_names.get(int(safe_float(item.get("f13"))), ""),
        }
        candidate, reason = _dynamic_us_candidate(normalized, route, observed_at)
    if candidate:
        candidate["source"] = f"eastmoney_delay_{market_key}_market"
        candidate["reason"] = (
            f"{market_key.upper()} 延迟市场横截面按成交、活跃度、动量、回踩和规模动态召回"
        )
        candidate["recall_metrics"].update(
            {
                "turnover_pct": nullable_float(item.get("f8")),
                "volume_ratio": nullable_float(item.get("f10")),
                "float_market_cap": nullable_float(item.get("f21")),
                "pb": nullable_float(item.get("f23")),
                "medium_return_pct": nullable_float(item.get("f24")),
                "listing_date": item.get("f26") or None,
                "listing_date_source": "eastmoney_delay_market" if item.get("f26") else None,
                "main_net_flow": nullable_float(item.get("f62")),
                "source_timestamp": timestamp,
            }
        )
        if market_key == "hk" and safe_float(
            candidate["recall_metrics"].get("market_cap")
        ) > 0:
            candidate["recall_metrics"].update(
                {
                    "market_cap_currency": "HKD",
                    "market_cap_kind": "total",
                    "market_cap_source_field": "f20",
                }
            )
        if safe_float(item.get("f10")) >= 1.2 or safe_float(item.get("f8")) >= 1.5:
            candidate["recall_routes"] = list(
                dict.fromkeys([*(candidate.get("recall_routes") or []), "activity"])
            )
    return candidate, reason, timestamp


def _fetch_eastmoney_dynamic_rows(
    market_key: str, *, use_backup: bool = False, deadline: float | None = None
) -> tuple[list[dict], dict]:
    """Scan one Eastmoney endpoint. Never splice ranking pages from different clocks."""

    if market_key == "hk":
        market_filter = "m:128+t:3,m:128+t:4"
    elif market_key == "us":
        market_filter = ",".join(
            f"m:{market}+t:{security_type}"
            for market in (105, 106, 107)
            for security_type in (1, 3)
        )
    else:
        raise ValueError(f"unsupported dynamic market: {market_key}")
    routes = (
        ("liquidity", "f6", "1"),
        ("activity", "f10", "1"),
        ("momentum", "f3", "1"),
        ("pullback", "f3", "0"),
        ("quality", "f20", "1"),
    )
    jobs = [(route, field, order, page) for route, field, order in routes for page in (1, 2)]
    observed_at = now_cn().isoformat(timespec="seconds")
    fields = "f2,f3,f5,f6,f8,f9,f10,f12,f13,f14,f20,f21,f23,f24,f25,f26,f62,f115,f124"
    discovery_deadline = deadline if deadline is not None else time.monotonic() + EASTMONEY_DISCOVERY_SECONDS
    raw_rows: list[tuple[dict, str]] = []
    completed = 0
    reported_totals: list[int] = []
    page_signatures: dict[str, dict[int, tuple[str, ...]]] = {}

    def fetch(job: tuple[str, str, str, int]) -> tuple[str, int, dict]:
        route, field, order, page = job
        remaining = discovery_deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("bounded discovery deadline exhausted")
        response = market_data_get_with_retry(
            EASTMONEY_BACKUP_URL if use_backup else EASTMONEY_DELAYED_URL,
            params={
                "pn": page,
                "pz": 100,
                "po": order,
                "np": 1,
                "fltt": 2,
                "invt": 2,
                "fid": field,
                "fs": market_filter,
                "fields": fields,
            },
            headers={"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"},
            timeout=(min(3, remaining), min(6, remaining)),
            retry_attempts=1,
        )
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            raise ValueError("Eastmoney market response is invalid")
        diff = payload["data"].get("diff")
        if not isinstance(diff, list) or len(diff) < 100:
            raise ValueError("Eastmoney market page is unexpectedly short")
        completed_at = now_cn().isoformat(timespec="seconds")
        payload["data"]["diff"] = [{**row, "_retrieved_at": completed_at} if isinstance(row, dict) else row for row in diff]
        return route, page, payload["data"]

    pending_jobs = list(jobs)
    retried_pages = 0
    # Retry failed/invalid route pages once; successful pages remain frozen.
    for recovery_pass in range(2):
        if not pending_jobs:
            break
        failed_jobs = []
        if recovery_pass:
            retried_pages += len(pending_jobs)
        with concurrent.futures.ThreadPoolExecutor(max_workers=5 if not recovery_pass else 2) as executor:
            futures = {executor.submit(fetch, job): job for job in pending_jobs}
            for future in concurrent.futures.as_completed(futures):
                try:
                    route, page, data = future.result()
                except Exception:
                    failed_jobs.append(futures[future])
                    continue
                completed += 1
                try:
                    reported_totals.append(int(data.get("total")))
                except (TypeError, ValueError):
                    pass
                page_rows = [item for item in (data.get("diff") or []) if isinstance(item, dict)]
                page_signatures.setdefault(route, {})[page] = tuple(
                    str(item.get("f12") or "") for item in page_rows
                )
                raw_rows.extend((item, route) for item in page_rows)
        pending_jobs = failed_jobs

    base_requested_pages = len(jobs)
    base_completed_pages = completed
    adaptive_requested_pages = 0
    adaptive_completed_pages = 0
    adaptive_stop_reason = "not_required"

    def eligible_symbol_count() -> int:
        valid = {}
        for item, route in raw_rows:
            candidate, _reason, _timestamp = _eastmoney_dynamic_candidate(
                item, route, market_key, observed_at
            )
            if (candidate and candidate.get("symbol")
                    and security_identity.assess_security(candidate, market_key)["eligible"]
                    and _listing_history_eligibility(candidate, market_key)["status"] != "INSUFFICIENT_HISTORY"):
                valid[str(candidate["symbol"])] = candidate
        # New liquidity pages must add usable source observations, not old
        # timestamps that happen to make the cardinality look sufficient.
        chronology = _dynamic_source_time_coverage(list(valid.values()), market_key, as_of=now_cn())
        return chronology["selected_source_fresh_count"]

    adaptive_trigger_eligible_size = eligible_symbol_count()
    adaptive_minimum = DYNAMIC_MARKET_MIN_ELIGIBLE[market_key] + (35 if market_key == "us" else 0)
    if adaptive_trigger_eligible_size < adaptive_minimum:
        adaptive_stop_reason = "max_pages_reached"
        maximum_page = HK_ADAPTIVE_LIQUIDITY_MAX_PAGE if market_key == "hk" else 8
        for page in range(3, maximum_page + 1):
            if time.monotonic() >= discovery_deadline:
                adaptive_stop_reason = "discovery_time_budget_exhausted"
                break
            adaptive_requested_pages += 1
            try:
                route, fetched_page, data = fetch(("liquidity", "f6", "1", page))
            except Exception:
                continue
            adaptive_completed_pages += 1
            completed += 1
            try:
                reported_totals.append(int(data.get("total")))
            except (TypeError, ValueError):
                pass
            page_rows = [item for item in (data.get("diff") or []) if isinstance(item, dict)]
            page_signatures.setdefault(route, {})[fetched_page] = tuple(
                str(item.get("f12") or "") for item in page_rows
            )
            raw_rows.extend((item, route) for item in page_rows)
            if eligible_symbol_count() >= adaptive_minimum:
                adaptive_stop_reason = "minimum_eligible_met"
                break

    raw_rows.sort(key=lambda pair: (str(pair[0].get("f12") or ""), pair[1]))
    rows: list[dict] = []
    excluded: dict[str, int] = {}
    source_times: list[int] = []
    for item, route in raw_rows:
        candidate, reason, timestamp = _eastmoney_dynamic_candidate(
            item, route, market_key, observed_at
        )
        if timestamp:
            source_times.append(timestamp)
        if candidate:
            if use_backup:
                candidate["source"] = f"eastmoney_push2_{market_key}_market"
                candidate["reason"] = f"{market_key.upper()} 备用行情按成交、活跃度、动量、回踩和规模动态召回"
                if candidate["recall_metrics"].get("listing_date"):
                    candidate["recall_metrics"]["listing_date_source"] = candidate["source"]
            rows.append(candidate)
        elif reason:
            excluded[reason] = excluded.get(reason, 0) + 1
    requested_pages = base_requested_pages + adaptive_requested_pages
    adaptive_symbols = {
        str(row.get("symbol") or "")
        for row in rows
        if (row.get("recall_metrics") or {}).get("liquidity_admission") == "intraday_scaled"
    }
    source_as_of = (
        dt.datetime.fromtimestamp(max(source_times), CN_TZ).isoformat(timespec="seconds")
        if source_times
        else None
    )
    return rows, {
        "discovery_source": (
            f"Eastmoney push2 {market_key.upper()} common-equity cross-section"
            if use_backup else "Eastmoney delayed common-equity cross-section"
        ),
        "discovery_retrieved_at": observed_at,
        "discovery_source_as_of": source_as_of,
        "discovery_reported_total": max(reported_totals) if reported_totals else None,
        "discovery_requested_pages": requested_pages,
        "discovery_completed_pages": completed,
        "discovery_base_requested_pages": base_requested_pages,
        "discovery_base_completed_pages": base_completed_pages,
        "discovery_retried_pages": retried_pages,
        "discovery_failed_base_pages": [{"route": job[0], "page": job[3]} for job in pending_jobs],
        "discovery_budget_seconds": EASTMONEY_DISCOVERY_SECONDS,
        "discovery_budget_exhausted": time.monotonic() >= discovery_deadline,
        "discovery_adaptive_requested_pages": adaptive_requested_pages,
        "discovery_adaptive_completed_pages": adaptive_completed_pages,
        "discovery_adaptive_trigger_eligible_size": adaptive_trigger_eligible_size,
        "discovery_adaptive_stop_reason": adaptive_stop_reason,
        "discovery_scan_scope": "bounded_route_pages",
        "discovery_full_exchange_scan": False,
        "discovery_page_scope": {route: sorted(pages) for route, pages in page_signatures.items()},
        "discovery_pagination_complete": bool(
            completed == requested_pages
            and _dynamic_page_signatures_are_unique(page_signatures)
            and len(set(reported_totals)) <= 1
        ),
        "discovery_page_signatures_unique": _dynamic_page_signatures_are_unique(page_signatures),
        "discovery_reported_totals_consistent": len(set(reported_totals)) <= 1,
        "raw_discovery_size": len(raw_rows),
        "adaptive_liquidity_policy_version": (
            HK_INTRADAY_LIQUIDITY_POLICY_VERSION if market_key == "hk" else None
        ),
        "adaptive_liquidity_unique_candidates": len(adaptive_symbols - {""}),
        "excluded_counts": excluded,
    }


def _merge_dynamic_market_rows(rows: list[dict], market_key: str) -> list[dict]:
    merged: dict[str, dict] = {}
    for item in rows:
        symbol = canonical_dynamic_market_symbol(item.get("symbol") or "", market_key)
        if not symbol:
            continue
        candidate = dict(item)
        candidate["symbol"] = symbol
        candidate["candidate_lineage"] = {"universe_origin": DYNAMIC_MARKET_ORIGIN}
        candidate["sources"] = list(
            dict.fromkeys([*(candidate.get("sources") or []), candidate.get("source")])
        )
        if symbol not in merged:
            merged[symbol] = candidate
            continue
        current = merged[symbol]
        # Never discard an exchange ETF flag just because a translated name
        # or a lower-priority quote provider was merged first.
        current["security_type_evidence"] = [
            *(current.get("security_type_evidence") or []),
            *(candidate.get("security_type_evidence") or []),
        ]
        if candidate.get("english_name") and not current.get("english_name"):
            current["english_name"] = candidate["english_name"]
        current["sources"] = list(
            dict.fromkeys([*(current.get("sources") or []), *(candidate.get("sources") or [])])
        )
        current["recall_routes"] = list(
            dict.fromkeys([*(current.get("recall_routes") or []), *(candidate.get("recall_routes") or [])])
        )
        current_metrics = current.setdefault("recall_metrics", {})
        current_stamp = _parse_dynamic_source_timestamp(current_metrics.get("source_timestamp"), market_key)
        candidate_stamp = _parse_dynamic_source_timestamp((candidate.get("recall_metrics") or {}).get("source_timestamp"), market_key)
        if candidate_stamp and (not current_stamp or candidate_stamp > current_stamp):
            # Price/change/amount/clock belong to one provider observation.
            # Do not graft a newer clock onto a different provider's values.
            prior_listing_date = current_metrics.get("listing_date")
            prior_listing_source = current_metrics.get("listing_date_source")
            current["recall_metrics"] = dict(candidate.get("recall_metrics") or {})
            if prior_listing_date and not current["recall_metrics"].get("listing_date"):
                current["recall_metrics"]["listing_date"] = prior_listing_date
                current["recall_metrics"]["listing_date_source"] = prior_listing_source
            current["source"] = candidate.get("source")
            current["observed_at"] = candidate.get("observed_at")
            current_metrics = current["recall_metrics"]
        for key, value in (candidate.get("recall_metrics") or {}).items():
            if key not in {"listing_date", "listing_date_source"}:
                # A lower-priority provider's cap, clock or turnover must not
                # be attached to an already selected observation.
                continue
            if current_metrics.get(key) in (None, "", 0) and value not in (None, "", 0):
                current_metrics[key] = value
    result = list(merged.values())
    for candidate in result:
        unique_evidence = []
        for evidence in candidate.get("security_type_evidence") or []:
            if evidence not in unique_evidence:
                unique_evidence.append(evidence)
        if unique_evidence:
            candidate["security_type_evidence"] = unique_evidence
        ensure_candidate_lineage(candidate, market_key)
    return result


def _dynamic_candidate_priority(candidate: dict, maxima: dict[str, float]) -> float:
    metrics = candidate.get("recall_metrics") or {}
    amount = max(0.0, safe_float(metrics.get("amount")))
    market_cap = max(0.0, safe_float(metrics.get("market_cap")))
    volume = max(0.0, safe_float(metrics.get("volume")))
    change_pct = safe_float(metrics.get("change_pct"))
    amount_score = math.log1p(amount) / max(maxima.get("amount", 1.0), 1.0)
    cap_score = math.log1p(market_cap) / max(maxima.get("market_cap", 1.0), 1.0)
    volume_score = math.log1p(volume) / max(maxima.get("volume", 1.0), 1.0)
    move_score = max(0.0, 1.0 - abs(change_pct - 2.0) / 14.0)
    route_count = len(set(candidate.get("recall_routes") or []))
    score = 38 * amount_score + 15 * cap_score + 12 * volume_score + 25 * move_score + min(10, route_count * 2)
    return round(score, 4)


def _dynamic_route_sort_key(candidate: dict, route: str) -> tuple:
    metrics = candidate.get("recall_metrics") or {}
    amount = safe_float(metrics.get("amount"))
    market_cap = safe_float(metrics.get("market_cap"))
    volume = safe_float(metrics.get("volume"))
    change_pct = safe_float(metrics.get("change_pct"))
    turnover_pct = safe_float(metrics.get("turnover_pct"))
    volume_ratio = safe_float(metrics.get("volume_ratio"))
    if route == "momentum":
        route_value = 1.0 - min(abs(change_pct - 3.0), 12.0) / 12.0
    elif route == "pullback":
        route_value = 1.0 - min(abs(change_pct + 2.0), 10.0) / 10.0
    elif route == "activity":
        route_value = volume_ratio * 3.0 + turnover_pct * 0.25 + math.log1p(max(amount, 0.0)) / 10.0
    elif route == "quality":
        route_value = math.log1p(max(market_cap, amount, 0.0))
    else:
        route_value = math.log1p(max(amount, 0.0))
    return (route_value, candidate.get("recall_priority_score", 0), amount, str(candidate.get("symbol") or ""))


def _dynamic_recall_manifest(selected: list[dict], market_key: str) -> list[dict]:
    manifest = []
    for rank, candidate in enumerate(selected, 1):
        lineage = ensure_candidate_lineage(candidate, market_key)
        manifest.append(
            {
                "symbol": candidate.get("symbol"),
                "recall_rank": rank,
                "recall_score": candidate.get("recall_priority_score"),
                "primary_route": candidate.get("selection_route") or lineage.get("primary_route"),
                "recall_routes": [item.get("route") for item in lineage.get("recall_routes") or []],
                "source": candidate.get("source"),
                "security_classification": candidate.get("security_classification"),
                "listing_history_eligibility": candidate.get("listing_history_eligibility"),
                "sources": list(
                    candidate.get("sources")
                    or ([candidate.get("source")] if candidate.get("source") else [])
                ),
                "observed_at": candidate.get("observed_at"),
                "recall_metrics": dict(candidate.get("recall_metrics") or {}),
            }
        )
    return manifest


def _a_share_recall_manifest(selected: list[dict]) -> list[dict]:
    """Publish the same code-level recall evidence already available for HK/US."""

    manifest: list[dict] = []
    for rank, candidate in enumerate(selected, 1):
        lineage = ensure_candidate_lineage(candidate, "a_share")
        manifest.append(
            {
                "symbol": candidate.get("code") or candidate.get("symbol"),
                "name": candidate.get("name"),
                "recall_rank": rank,
                "recall_score": round(safe_float(_candidate_recall_priority(candidate)[0]), 4),
                "primary_route": candidate.get("selection_route") or _selection_route_for_candidate(candidate),
                "recall_routes": [item.get("route") for item in lineage.get("recall_routes") or []],
                "source": candidate.get("source"),
                "observed_at": candidate.get("observed_at"),
                "board": candidate.get("a_share_board") or a_share_board(str(candidate.get("code") or "")),
            }
        )
    return manifest


def build_point_in_time_universe(
    generated_at: dt.datetime,
    signal_date: str,
    trade_windows: dict,
    recall_rows: dict[str, list[dict]],
    scored_rows: dict[str, list[dict]],
) -> dict:
    """Freeze every recalled member before outcomes exist.

    This ledger is intentionally larger than the displayed shortlist.  It is
    the only admissible population for the parallel rank model and prevents a
    future winner from being retroactively inserted into an old universe.
    """

    markets: dict[str, dict] = {}
    targets = {"a_share": A_SHARE_RECALL_TARGET, "hk": HK_RECALL_TARGET, "us": US_RECALL_TARGET}
    for market_key in ("a_share", "hk", "us"):
        enriched_by_code = {
            str(item.get("code") or item.get("symbol") or "").lower(): item
            for item in (scored_rows.get(market_key) or [])
        }
        members: list[dict] = []
        for recall_rank, recalled in enumerate(recall_rows.get(market_key) or [], 1):
            code = str(recalled.get("code") or recalled.get("symbol") or "")
            if not code:
                continue
            candidate = enriched_by_code.get(code.lower()) or recalled
            lineage = ensure_candidate_lineage(candidate, market_key)
            v2 = candidate.get("v2") or {}
            groups = v2.get("factor_groups") or {}
            feature_snapshot = {
                "technical": nullable_float((groups.get("technical") or {}).get("score")),
                "industry": nullable_float((groups.get("industry") or {}).get("score")),
                "liquidity_flow": nullable_float((groups.get("liquidity_flow") or {}).get("score")),
                "quality": nullable_float((groups.get("quality") or {}).get("score")),
                "event": nullable_float((groups.get("event") or {}).get("score")),
                "rule_score": nullable_float(v2.get("rule_score")),
                "legacy_recommendation": nullable_float(
                    candidate.get("recommendation_degree", candidate.get("confidence"))
                ),
            }
            members.append(
                {
                    "market": market_key,
                    "code": code,
                    "name": candidate.get("name") or recalled.get("name"),
                    "recall_rank": recall_rank,
                    "primary_route": recalled.get("selection_route") or lineage.get("primary_route"),
                    "recall_routes": [item.get("route") for item in lineage.get("recall_routes") or []],
                    "source": recalled.get("source") or candidate.get("source"),
                    "observed_at": recalled.get("observed_at") or candidate.get("observed_at"),
                    "entry_reference_price": nullable_float(candidate.get("entry_price") or candidate.get("price")),
                    "feature_snapshot": feature_snapshot,
                    "feature_complete": all(value is not None for value in feature_snapshot.values()),
                }
            )
        window = trade_windows[market_key]
        markets[market_key] = {
            "target_count": targets[market_key],
            "member_count": len(members),
            "complete": len(members) == targets[market_key],
            "entry_trade_date": window.get("entry_trade_date"),
            "forecast_end_trade_date": window.get("forecast_end_trade_date"),
            "members": members,
        }
    identity = {
        "contract_version": "point-in-time-universe-v1",
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "signal_date": signal_date,
        "markets": markets,
    }
    digest = hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {**identity, "sha256": digest}


def select_dynamic_market_pool(
    rows: list[dict], market_key: str, target: int | None = None
) -> tuple[list[dict], dict]:
    if market_key not in {"hk", "us"}:
        raise ValueError(f"unsupported dynamic market: {market_key}")
    target = int(target or {"hk": HK_RECALL_TARGET, "us": US_RECALL_TARGET}[market_key])
    merged_candidates = _merge_dynamic_market_rows(rows, market_key)
    candidates = []
    admission_exclusions = []
    for candidate in merged_candidates:
        classification = security_identity.assess_security(candidate, market_key)
        listing = _listing_history_eligibility(candidate, market_key)
        candidate["security_classification"] = classification
        candidate["listing_history_eligibility"] = listing
        candidate["role"] = "动态市场股票" if classification["verified"] else "动态市场研究证券（类型未核验）"
        if not classification["eligible"] or listing["status"] == "INSUFFICIENT_HISTORY":
            admission_exclusions.append({"symbol": candidate["symbol"], "name": candidate.get("name"), "reason": "SECURITY_TYPE_EXCLUDED" if not classification["eligible"] else "INSUFFICIENT_LISTED_HISTORY", "listing_history": listing, "security_classification": classification})
            continue
        candidates.append(candidate)
    maxima = {
        key: max((math.log1p(max(0.0, safe_float((row.get("recall_metrics") or {}).get(key)))) for row in candidates), default=1.0)
        for key in ("amount", "market_cap", "volume")
    }
    for candidate in candidates:
        candidate["recall_priority_score"] = _dynamic_candidate_priority(candidate, maxima)
    route_targets = dict(DYNAMIC_MARKET_ROUTE_TARGETS[market_key])
    # Allocate the narrower activity/quality routes first; liquidity is a
    # universal safety route and therefore remains the final fair-fill bucket.
    allocation_order = ("activity", "quality", "momentum", "pullback", "liquidity")
    selected: list[dict] = []
    selected_symbols: set[str] = set()
    for route in allocation_order:
        matches = [
            row
            for row in candidates
            if route in set(row.get("recall_routes") or []) and row.get("symbol") not in selected_symbols
        ]
        matches.sort(key=lambda row: _dynamic_route_sort_key(row, route), reverse=True)
        for candidate in matches[: max(0, int(route_targets.get(route, 0)))]:
            candidate["selection_route"] = route
            selected.append(candidate)
            selected_symbols.add(str(candidate.get("symbol") or ""))
    if len(selected) < target:
        ranked = sorted(candidates, key=lambda row: (-safe_float(row.get("recall_priority_score")), str(row.get("symbol") or "")))
        for candidate in ranked:
            symbol = str(candidate.get("symbol") or "")
            if not symbol or symbol in selected_symbols:
                continue
            candidate["selection_route"] = "liquidity"
            selected.append(candidate)
            selected_symbols.add(symbol)
            if len(selected) >= target:
                break
    selected = selected[:target]
    selected.sort(key=lambda row: (-safe_float(row.get("recall_priority_score")), str(row.get("symbol") or "")))
    route_counts = {route: 0 for route in route_targets}
    route_hit_counts = {route: 0 for route in route_targets}
    for candidate in selected:
        primary = str(candidate.get("selection_route") or "liquidity")
        route_counts[primary] = route_counts.get(primary, 0) + 1
        hits = set(candidate.get("recall_routes") or [])
        for route in route_hit_counts:
            if route in hits:
                route_hit_counts[route] += 1
    route_shortfalls = {
        route: quota - route_counts.get(route, 0)
        for route, quota in route_targets.items()
        if route_counts.get(route, 0) < quota
    }
    coverage = {
        "recall_policy_version": DYNAMIC_MARKET_RECALL_POLICY_VERSION,
        "universe_origin": DYNAMIC_MARKET_ORIGIN,
        "universe_scope": "provider_bounded_common_equity_cross_section",
        "coverage_claim": "bounded_dynamic_scan",
        "admission_policy_version": "verified-products-and-listed-history-v1",
        "admission_excluded_count": len(admission_exclusions),
        "admission_exclusions": admission_exclusions,
        "eligible_discovery_size": len(candidates),
        "min_eligible_discovery_size": DYNAMIC_MARKET_MIN_ELIGIBLE[market_key],
        "recall_target": target,
        "recall_selected_size": len(selected),
        "recall_shortfall": max(0, target - len(selected)),
        "route_targets": route_targets,
        "route_counts": route_counts,
        "route_hit_counts": route_hit_counts,
        "route_shortfalls": route_shortfalls,
        "recall_manifest": _dynamic_recall_manifest(selected, market_key),
    }
    return selected, coverage


def _load_dynamic_market_cache(
    market_key: str,
    max_age_hours: float = 24.0 * 14,
    *,
    as_of: dt.datetime | None = None,
) -> tuple[list[dict], dict] | None:
    try:
        payload = json.loads(DYNAMIC_MARKET_CACHE.read_text(encoding="utf-8"))
        section = ((payload.get("markets") or {}).get(market_key) or {})
        retrieved_at = dt.datetime.fromisoformat(str(section.get("cached_at") or ""))
        if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
            return None
        age_hours = ((as_of or now_cn()) - retrieved_at.astimezone(CN_TZ)).total_seconds() / 3600
        rows = section.get("candidates") or []
        coverage = section.get("coverage") or {}
        target = {"hk": HK_RECALL_TARGET, "us": US_RECALL_TARGET}[market_key]
        if age_hours < 0 or age_hours > max_age_hours or len(rows) != target:
            return None
    except (OSError, ValueError, TypeError):
        return None
    cached_rows = [dict(row) for row in rows if isinstance(row, dict)]
    if any(not security_identity.assess_security(row, market_key)["eligible"] or _listing_history_eligibility(row, market_key)["status"] == "INSUFFICIENT_HISTORY" for row in cached_rows):
        return None
    for row in cached_rows:
        lineage = dict(row.get("candidate_lineage") or {})
        lineage["universe_origin"] = DYNAMIC_MARKET_CACHE_ORIGIN
        row["candidate_lineage"] = lineage
    cached_coverage = dict(coverage)
    source_time_coverage = _dynamic_source_time_coverage(cached_rows, market_key, as_of=as_of)
    if (market_key == "hk" and source_time_coverage["selected_source_fresh_count"] != target
            or source_time_coverage.get("selected_source_fresh_coverage", 0.0) < DYNAMIC_MARKET_MIN_SCORE_COVERAGE):
        return None
    cached_coverage.update(
        {
            "universe_origin": DYNAMIC_MARKET_CACHE_ORIGIN,
            "discovery_cache_age_hours": round(age_hours, 2),
            "discovery_cache_used": True,
            **source_time_coverage,
        }
    )
    return cached_rows, cached_coverage


def _save_dynamic_market_cache(market_key: str, candidates: list[dict], coverage: dict) -> None:
    try:
        payload = json.loads(DYNAMIC_MARKET_CACHE.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            payload = {}
    except (OSError, ValueError):
        payload = {}
    payload.setdefault("markets", {})[market_key] = {
        "cached_at": now_cn().isoformat(timespec="seconds"),
        "candidates": candidates,
        "coverage": coverage,
    }
    try:
        DYNAMIC_MARKET_CACHE.parent.mkdir(parents=True, exist_ok=True)
        temp_path = DYNAMIC_MARKET_CACHE.with_suffix(".tmp")
        temp_path.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        temp_path.replace(DYNAMIC_MARKET_CACHE)
    except OSError:
        pass


def _complete_dynamic_market_coverage(
    selected: list[dict],
    coverage: dict,
    discovery: dict,
    market_key: str,
    *,
    as_of: dt.datetime | None = None,
) -> dict:
    completed = {**coverage, **discovery}
    completed["deduped_discovery_size"] = completed.get("eligible_discovery_size", 0)
    completed["source_counts"] = recall_source_counts(selected, market_key) if selected else {}
    completed.update(_dynamic_source_time_coverage(selected, market_key, as_of=as_of))
    return completed


def _dynamic_market_discovery_is_live_complete(coverage: dict, market_key: str) -> bool:
    return bool(
        coverage.get("discovery_pagination_complete")
        and coverage.get("eligible_discovery_size", 0) >= DYNAMIC_MARKET_MIN_ELIGIBLE[market_key]
        and coverage.get("recall_selected_size") == coverage.get("recall_target")
        and coverage.get("selected_source_fresh_coverage", 0.0) >= DYNAMIC_MARKET_MIN_SCORE_COVERAGE
    )


def _select_fresh_dynamic_pool(rows: list[dict], market_key: str, *, as_of=None) -> tuple[list[dict], dict]:
    merged = _merge_dynamic_market_rows(rows, market_key)
    chronology = _dynamic_source_time_coverage(merged, market_key, as_of=as_of)
    stale = set(chronology["selected_source_stale_symbols"])
    fresh_rows = [row for row in merged if row["symbol"] not in stale]
    fresh_selected, fresh_coverage = select_dynamic_market_pool(fresh_rows, market_key)
    # HK recovery must be triggered by a short fresh pool. Never let an old
    # ranking row turn 209 eligible current observations into an apparent 210.
    if market_key == "hk" or (
        fresh_coverage["eligible_discovery_size"] >= DYNAMIC_MARKET_MIN_ELIGIBLE[market_key]
        and fresh_coverage["recall_shortfall"] == 0
    ):
        fresh_coverage["discovery_stale_excluded_count"] = len(stale)
        fresh_coverage["discovery_stale_excluded_symbols"] = sorted(stale)
        return fresh_selected, fresh_coverage
    # Never call an undersized scan healthy: retain evidence of the fallback.
    return select_dynamic_market_pool(merged, market_key)


def load_dynamic_market_pool(
    market_key: str, *, as_of: dt.datetime | None = None
) -> tuple[list[dict], dict]:
    if market_key not in {"hk", "us"}:
        raise ValueError(f"unsupported dynamic market: {market_key}")

    attempts: list[dict] = []

    def live_pool(rows: list[dict], discovery: dict) -> tuple[list[dict], dict] | None:
        selected, coverage = _select_fresh_dynamic_pool(rows, market_key, as_of=as_of)
        coverage = _complete_dynamic_market_coverage(
            selected, coverage, discovery, market_key, as_of=as_of
        )
        attempts.append({
            key: coverage.get(key) for key in (
                "discovery_source", "discovery_completed_pages", "discovery_requested_pages",
                "discovery_pagination_complete", "discovery_source_as_of", "eligible_discovery_size",
                "recall_selected_size", "selected_source_fresh_count", "excluded_counts",
                "admission_excluded_count", "discovery_budget_exhausted", "discovery_stale_excluded_count",
                "hk_quote_batches_requested", "hk_quote_batches_completed", "hk_quote_recovered_symbols",
                "us_quote_batches_requested", "us_quote_batches_completed", "us_quote_recovered_symbols",
            )
        })
        coverage["discovery_attempts"] = attempts
        if not _dynamic_market_discovery_is_live_complete(coverage, market_key):
            return None
        _save_dynamic_market_cache(market_key, selected, coverage)
        return selected, coverage

    directory = _us_security_directory((as_of or now_cn()).date().isoformat()) if market_key == "us" else {}
    deadline = time.monotonic() + EASTMONEY_DISCOVERY_SECONDS
    primary_rows, primary_discovery = _fetch_eastmoney_dynamic_rows(market_key, deadline=deadline)
    if market_key == "us":
        _attach_security_directory(primary_rows, directory)
        primary_discovery["security_directory_status"] = "AVAILABLE" if directory else "UNAVAILABLE_NAME_SCREEN_ONLY"
    result = live_pool(primary_rows, primary_discovery)
    if result is not None:
        return result

    # Near the open, the delayed feed may lack sufficient turnover or fail
    # outright. An independent source must pass all the same checks.
    # Attempt a complete second scan using its own f124, f20 and page checks
    # within the original deadline. An incomplete scan cannot certify a pool.
    if time.monotonic() < deadline:
        backup_rows, backup_discovery = _fetch_eastmoney_dynamic_rows(
            market_key, use_backup=True, deadline=deadline
        )
        if market_key == "us":
            _attach_security_directory(backup_rows, directory)
            backup_discovery["security_directory_status"] = primary_discovery["security_directory_status"]
        result = live_pool(backup_rows, backup_discovery)
        if result is not None:
            return result

    sina_rows, sina_discovery = (
        _fetch_sina_hk_dynamic_rows() if market_key == "hk" else _fetch_sina_us_dynamic_rows()
    )
    if market_key == "us":
        _attach_security_directory(sina_rows, directory)
        sina_discovery["security_directory_status"] = primary_discovery["security_directory_status"]
    result = live_pool(sina_rows, sina_discovery)
    if result is not None:
        return result

    combined_rows = [*primary_rows, *sina_rows]
    selected, coverage = _select_fresh_dynamic_pool(combined_rows, market_key, as_of=as_of)
    if attempts:
        coverage["discovery_attempts"] = attempts
    coverage.update(
        {
            "discovery_source": "Eastmoney delayed + Sina Finance partial fallback",
            "discovery_retrieved_at": now_cn().isoformat(timespec="seconds"),
            "discovery_source_as_of": primary_discovery.get("discovery_source_as_of"),
            "discovery_reported_total": max(
                int(primary_discovery.get("discovery_reported_total") or 0),
                int(sina_discovery.get("discovery_reported_total") or 0),
            ) or None,
            "discovery_requested_pages": int(primary_discovery.get("discovery_requested_pages") or 0)
            + int(sina_discovery.get("discovery_requested_pages") or 0),
            "discovery_completed_pages": int(primary_discovery.get("discovery_completed_pages") or 0)
            + int(sina_discovery.get("discovery_completed_pages") or 0),
            "discovery_pagination_complete": False,
            "raw_discovery_size": int(primary_discovery.get("raw_discovery_size") or 0)
            + int(sina_discovery.get("raw_discovery_size") or 0),
            "deduped_discovery_size": coverage.get("eligible_discovery_size", 0),
            "source_counts": recall_source_counts(selected, market_key) if selected else {},
            "excluded_counts": {
                "primary": primary_discovery.get("excluded_counts") or {},
                "fallback": sina_discovery.get("excluded_counts") or {},
            },
        }
    )
    coverage.update(_dynamic_source_time_coverage(selected, market_key, as_of=as_of))
    cached = _load_dynamic_market_cache(market_key, as_of=as_of)
    if cached is not None:
        cached_rows, cached_coverage = cached
        if attempts:
            cached_coverage["discovery_attempts"] = attempts
        cached_coverage["live_discovery_failure"] = {
            "completed_pages": coverage.get("discovery_completed_pages"),
            "requested_pages": coverage.get("discovery_requested_pages"),
            "eligible_discovery_size": coverage.get("eligible_discovery_size"),
        }
        return cached_rows, cached_coverage
    return selected, coverage


def now_cn() -> dt.datetime:
    return dt.datetime.now(CN_TZ)


def is_trade_weekday(day: dt.date) -> bool:
    return day.weekday() < 5


def previous_weekday(day: dt.date) -> dt.date:
    day -= dt.timedelta(days=1)
    while not is_trade_weekday(day):
        day -= dt.timedelta(days=1)
    return day


def next_weekday(day: dt.date) -> dt.date:
    day += dt.timedelta(days=1)
    while not is_trade_weekday(day):
        day += dt.timedelta(days=1)
    return day


def market_session(market_key: str, moment: dt.datetime | None = None) -> dict:
    moment = moment or now_cn()
    minutes = moment.hour * 60 + moment.minute
    if not is_trade_weekday(moment.date()):
        return {"session": "closed", "label": "休市", "market": market_key}
    if market_key == "a_share":
        if 9 * 60 + 15 <= minutes < 9 * 60 + 30:
            return {"session": "pre", "label": "集合竞价", "market": market_key}
        if 9 * 60 + 30 <= minutes < 11 * 60 + 30 or 13 * 60 <= minutes < 15 * 60:
            return {"session": "regular", "label": "盘中", "market": market_key}
        if 15 * 60 <= minutes < 15 * 60 + 30:
            return {"session": "post", "label": "盘后", "market": market_key}
        return {"session": "closed", "label": "非交易时段", "market": market_key}
    if market_key == "hk":
        if 9 * 60 <= minutes < 9 * 60 + 30:
            return {"session": "pre", "label": "盘前", "market": market_key}
        if 9 * 60 + 30 <= minutes < 12 * 60 or 13 * 60 <= minutes < 16 * 60:
            return {"session": "regular", "label": "盘中", "market": market_key}
        if 16 * 60 <= minutes < 16 * 60 + 10:
            return {"session": "post", "label": "盘后", "market": market_key}
        return {"session": "closed", "label": "非交易时段", "market": market_key}
    return {"session": "unknown", "label": "实时", "market": market_key}


def yahoo_session_from_meta(meta: dict) -> dict:
    periods = meta.get("currentTradingPeriod") or {}
    now_ts = int(time.time())
    for key, label in (("pre", "盘前"), ("regular", "盘中"), ("post", "盘后")):
        period = periods.get(key) or {}
        start = int(period.get("start") or 0)
        end = int(period.get("end") or 0)
        if start and end and start <= now_ts <= end:
            return {"session": key, "label": label}
    return {"session": "closed", "label": "非交易时段"}


def add_trade_weekdays(day: dt.date, count: int) -> dt.date:
    for _ in range(count):
        day = next_weekday(day)
    return day


def default_signal_date(today: dt.date | None = None) -> dt.date:
    current = now_cn()
    today = today or current.date()
    if today > current.date():
        return previous_weekday(today)
    if not is_trade_weekday(today):
        return previous_weekday(today)
    if current.time() < dt.time(15, 30):
        return previous_weekday(today)
    return today


def default_target_date() -> dt.date:
    current = now_cn()
    today = current.date()
    if not is_trade_weekday(today):
        return next_weekday(today)
    return today


def snapshot_slug(moment: dt.datetime | None = None) -> str:
    moment = moment or now_cn()
    return moment.strftime("%H%M%S")


def parse_cache_name(path: pathlib.Path) -> tuple[str, str, str] | None:
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})(?:_(\d{6}))?\.json", path.name)
    if not match:
        return None
    return match.group(1), match.group(2), match.group(3) or "000000"


def summarize_decision(decision: dict) -> dict:
    primary = decision.get("primary") or decision.get("blocked_candidate")
    summary = {
        "action": decision.get("action"),
        "title": decision.get("title"),
        "message": decision.get("message"),
        "has_primary": bool(decision.get("primary")),
    }
    if primary:
        two_week_range = primary.get("estimated_2w_range") or {}
        two_day_range = primary.get("estimated_2d_range") or {}
        summary.update(
            {
                "code": primary.get("code"),
                "name": primary.get("name"),
                "confidence": primary.get("recommendation_degree") or primary.get("confidence"),
                "recommendation_degree": primary.get("recommendation_degree") or primary.get("confidence"),
                "estimated_2w_range": two_week_range.get("text") if isinstance(two_week_range, dict) else None,
                "estimated_2d_range": two_day_range.get("text") if isinstance(two_day_range, dict) else None,
                "entry_price": primary.get("entry_price") or primary.get("price"),
                "current_change_pct": primary.get("current_change_pct") or primary.get("change_pct"),
                "realtime_session": ((primary.get("realtime") or {}).get("session_label")),
                "risk_count": len(primary.get("risk_flags") or []),
                "hard_risk_count": primary.get("hard_risk_count", 0),
                "blocker_level": blocker_level(decision, primary),
                "score": primary.get("score"),
                "reason_tags": primary.get("reason_tags"),
            }
        )
    return summary


def is_global_ten_day_decision(decision: object) -> bool:
    return bool(
        isinstance(decision, dict)
        and decision.get("contract_version") == "global-10d-v1"
        and decision.get("decision_scope") == "global_10d"
        and decision.get("action_basis") == "strict_cross_market_gate_v1"
    )


def summarize_history_outcome(pick: dict) -> dict | None:
    outcome = pick.get("ten_day_outcome") or pick.get("outcome")
    if not isinstance(outcome, dict):
        return None
    keys = (
        "schema_version",
        "track",
        "status",
        "prediction_id",
        "model_id",
        "label_version",
        "source_snapshot",
        "market",
        "code",
        "probability",
        "expected_net_utility",
        "tail_risk",
        "entry_trade_date",
        "forecast_end_trade_date",
        "horizon_trade_sessions",
        "entry_policy",
        "exit_policy",
        "sampling_policy",
        "entry_at",
        "entry_price",
        "entry_source",
        "exit_at",
        "exit_price",
        "exit_source",
        "gross_total_return",
        "net_total_return",
        "transaction_cost",
        "corporate_action_adjusted",
        "calendar_id",
        "calendar_version",
        "currency",
        "fx_rate_source",
        "positive_label",
        "settled_at",
    )
    summary = {key: outcome.get(key) for key in keys if key in outcome}
    return summary or None


def summarize_pick(
    pick: dict,
    shadow_outcome_map: dict[str, dict] | None = None,
    executable_outcome_map: dict[str, dict] | None = None,
    source_snapshot: str | None = None,
) -> dict:
    legacy_decision = pick.get("decision") or {}
    raw_global = pick.get("global_decision")
    is_global = is_global_ten_day_decision(raw_global)
    global_decision = raw_global if is_global else None
    action = (global_decision or {}).get("action") or ("NO_VALID_PICK" if is_global else "LEGACY_ONLY")
    summary = {
        "target_date": pick.get("target_date"),
        "signal_date": pick.get("signal_date"),
        "generated_at": pick.get("generated_at"),
        "generated_label": pick.get("generated_label"),
        "snapshot_key": pick.get("snapshot_key"),
        "forecast_end_date": pick.get("forecast_end_date"),
        "forecast_horizon": pick.get("forecast_horizon"),
        "model_version": pick.get("model_version"),
        "history_kind": "global_10d_v1" if is_global else "legacy_snapshot",
        "decision_scope": "global_10d" if is_global else "legacy_market_rules",
        "action": action,
        "title": (
            "跨市场候选待复核"
            if action == "REVIEW_EXECUTABLE_PICK"
            else "当前没有可执行跨市场候选"
        )
        if is_global
        else "Legacy 规则快照",
        "message": " · ".join((global_decision or {}).get("blocker_codes") or [])
        if is_global
        else "PRE_GLOBAL_10D_CONTRACT",
        "has_primary": bool((global_decision or {}).get("primary")) if is_global else False,
        "global_decision": global_decision if is_global else None,
        "a_share_legacy": summarize_decision(legacy_decision),
    }
    # Formal performance is ledger-authoritative. Snapshot-embedded outcomes
    # remain historical evidence only and cannot enter the executable cohort.
    executable_outcome = history_evaluation.matching_outcome(
        pick,
        executable_outcome_map or {},
        history_evaluation.EXECUTABLE_TRACK,
        source_snapshot,
    )
    if executable_outcome:
        summary["outcome"] = summarize_history_outcome({"outcome": executable_outcome})
    shadow_outcome = history_evaluation.matching_outcome(
        pick,
        shadow_outcome_map or {},
        history_evaluation.SHADOW_TRACK,
        source_snapshot,
    )
    if shadow_outcome:
        summary["shadow_outcome"] = summarize_history_outcome({"outcome": shadow_outcome})
    markets = pick.get("markets") or {}
    if markets:
        summary["markets"] = {
            key: summarize_decision((section or {}).get("decision") or {})
            for key, section in markets.items()
        }
    return history_evaluation.annotate_formal_sample(summary)


def blocker_level(decision: dict, primary: dict | None = None) -> str:
    if decision.get("primary"):
        return "pass"
    message = decision.get("message") or ""
    hard = safe_float((primary or {}).get("hard_risk_count"))
    risk_count = len((primary or {}).get("risk_flags") or [])
    if "指数环境触发高风险拦截" in message or hard >= 2 or risk_count >= 5:
        return "hard_block"
    if "推荐度低于" in message or "预估下行空间" in message:
        return "soft_block"
    return "no_signal"


def latest_decision_days(rows: list[dict]) -> list[dict]:
    by_date: dict[str, dict] = {}
    for row in rows:
        key = row.get("target_date") or row.get("signal_date") or row.get("snapshot_key") or row.get("cache_key")
        current = by_date.get(key)
        if current is None or (
            current.get("history_kind") != "global_10d_v1" and row.get("history_kind") == "global_10d_v1"
        ):
            by_date[key] = row
    return list(by_date.values())


def history_metadata(
    rows: list[dict],
    days: list[dict],
    view: str,
    returned_count: int,
    performance: dict | None = None,
) -> dict:
    contract_days = [row for row in days if row.get("history_kind") == "global_10d_v1"]
    legacy_days = [row for row in days if row.get("history_kind") == "legacy_snapshot"]
    performance = performance or history_evaluation.evaluate_formal_performance(rows)
    selected_count = len(rows) if view == "raw" else len(days)
    return {
        "view": view,
        "raw_run_count": len(rows),
        "decision_day_count": len(days),
        "duplicate_run_count": max(0, len(rows) - len(days)),
        "global_contract_day_count": len(contract_days),
        "legacy_day_count": len(legacy_days),
        "no_valid_pick_day_count": sum(
            1 for row in contract_days if (row.get("global_decision") or {}).get("action") == "NO_VALID_PICK"
        ),
        "executable_prediction_count": int(performance.get("executable_prediction_count") or 0),
        "pending_settlement_count": int(performance.get("pending_settlement_count") or 0),
        "settled_sample_count": int(performance.get("settled_sample_count") or 0),
        "invalid_settlement_count": int(performance.get("invalid_settlement_count") or 0),
        "missing_outcome_count": int(performance.get("missing_outcome_count") or 0),
        "performance": performance,
        "returned_count": returned_count,
        "has_more": selected_count > returned_count,
    }


def history_payload(limit: int = 30, view: str = "daily") -> dict:
    shadow_inventory = history_evaluation.load_ledger_inventory(
        OUTCOMES,
        history_evaluation.SHADOW_TRACK,
    )
    executable_inventory = history_evaluation.load_ledger_inventory(
        EXECUTABLE_OUTCOMES,
        history_evaluation.EXECUTABLE_TRACK,
    )
    shadow_outcome_map = shadow_inventory["records"]
    executable_outcome_map = executable_inventory["records"]
    rows = []
    snapshots = {}
    for path in PICKS.glob("*.json"):
        parsed = parse_cache_name(path)
        if not parsed:
            continue
        try:
            pick = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        snapshots[path.name] = pick
        summary = summarize_pick(
            pick,
            shadow_outcome_map,
            executable_outcome_map,
            path.name,
        )
        summary["cache_key"] = path.name
        rows.append(summary)
    rows.sort(key=lambda item: (item.get("target_date") or "", item.get("generated_at") or ""), reverse=True)
    days = latest_decision_days(rows)
    view = "raw" if view == "raw" else "daily"
    selected_rows = rows if view == "raw" else days
    history = selected_rows[:limit]
    rule_outcome_batches = rule_outcome_ledger.load_rule_outcome_batches(
        OUTCOMES / "rule-settlements"
    )
    evaluation = history_evaluation.build_history_evaluation(
        rows,
        snapshots,
        shadow_inventory,
        executable_inventory,
        rule_outcome_batches,
    )
    observation_cohorts = model_observation_ledger.load_observation_cohorts(
        OUTCOMES / "observations"
    )
    observation_batches = observation_outcome_ledger.load_outcome_batches(
        OUTCOMES / "observation-settlements"
    )
    observation_performance = history_evaluation.evaluate_observation_performance(
        observation_cohorts,
        observation_batches,
    )
    observation_summary = model_observation_ledger.summarize_observation_cohorts(
        observation_cohorts
    )
    observation_summary.update(
        {
            "settlement_status": observation_performance["status"],
            "outcome_prediction_count": observation_performance["prediction_count"],
            "pending_maturity_count": observation_performance["pending_maturity_count"],
            "pending_data_count": observation_performance["pending_data_count"],
            "settled_count": observation_performance["settled_count"],
            "untracked_count": observation_performance["untracked_count"],
        }
    )
    evaluation["observation_ledger"] = observation_summary
    evaluation["observation_performance"] = observation_performance

    latest = None
    latest_path = PICKS / "latest.json"
    if latest_path.exists():
        try:
            latest_pick = json.loads(latest_path.read_text(encoding="utf-8"))
            latest = summarize_pick(latest_pick, shadow_outcome_map, executable_outcome_map)
        except Exception:
            latest = None
    meta = history_metadata(rows, days, view, len(history), evaluation["performance"])
    meta["shadow_ledger"] = evaluation["shadow_ledger"]
    meta["executable_ledger"] = evaluation["executable_ledger"]
    meta["observation_ledger"] = observation_summary
    meta["observation_performance"] = observation_performance
    meta["rule_outcome_tracking"] = evaluation["rule_outcome_tracking"]
    opportunity_tracking = opportunity_outcome_ledger.evaluate_opportunity_performance(
        opportunity_outcome_ledger.load_opportunity_outcome_batches(
            OUTCOMES / "opportunity-settlements"
        )
    )
    meta["opportunity_outcome_tracking"] = opportunity_tracking
    evaluation["opportunity_outcome_tracking"] = opportunity_tracking
    return {
        "ok": True,
        "time": now_cn().isoformat(timespec="seconds"),
        "latest": latest,
        "meta": meta,
        "history_evaluation": evaluation,
        "history": history,
    }


def load_pick_snapshot(snapshot_key: str) -> dict | None:
    if not snapshot_key or "/" in snapshot_key or not snapshot_key.endswith(".json"):
        return None
    path = PICKS / snapshot_key
    if not path.exists() or not parse_cache_name(path):
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def safe_float(value, default: float = 0.0) -> float:
    try:
        if value in (None, "", "-"):
            return default
        return float(value)
    except Exception:
        return default


def automation_metadata() -> dict:
    """Describe the generation attempt without depending on one scheduler."""
    raw_attempt = os.environ.get("GENERATION_ATTEMPT") or os.environ.get("GITHUB_RUN_ATTEMPT") or "1"
    try:
        generation_attempt = max(1, int(raw_attempt))
    except (TypeError, ValueError):
        generation_attempt = 1
    run_id = (
        os.environ.get("EVENT_PIPELINE_RUN_ID")
        or os.environ.get("GITHUB_RUN_ID")
        or os.environ.get("CF_PAGES_COMMIT_SHA")
    )
    if run_id:
        run_id = f"{run_id}:{generation_attempt}"
    else:
        run_id = f"local:{now_cn().strftime('%Y%m%dT%H%M%S%z')}:{generation_attempt}"
    scheduler_delay = os.environ.get("SCHEDULER_DELAY_SECONDS")
    scheduled_slot = os.environ.get("SCHEDULED_SLOT") or os.environ.get("SCHEDULE_GATE_SLOT") or None
    scheduled_invocation = os.environ.get("SCHEDULED_INVOCATION_SLOT") or None
    source_invocation = os.environ.get("SCHEDULED_SOURCE_INVOCATION_SLOT") or None
    recovery_mode = os.environ.get("SCHEDULE_RECOVERY_MODE") or "none"
    generation_started_at = (
        os.environ.get("SCHEDULE_GENERATION_STARTED_AT")
        or os.environ.get("SCHEDULE_GATE_EVALUATED_AT")
        or now_cn().isoformat(timespec="seconds")
    )
    return {
        "trigger": os.environ.get("AUTOMATION_TRIGGER") or os.environ.get("GITHUB_EVENT_NAME") or "local",
        "scheduled_slot": scheduled_slot,
        "scheduled_invocation_slot": scheduled_invocation,
        "source_invocation_slot": source_invocation,
        "scheduler_delay_seconds": int(scheduler_delay) if scheduler_delay else None,
        "recovery_mode": recovery_mode,
        "generation_attempt": generation_attempt,
        "run_id": run_id,
        "scheduler_health": {
            "contract_version": "scheduler-health-v1",
            "source_invocation_slot": source_invocation,
            "effective_checkpoint": scheduled_slot,
            "effective_invocation_slot": scheduled_invocation,
            "scheduler_start_delay_seconds": int(scheduler_delay) if scheduler_delay else None,
            "recovery_mode": recovery_mode,
            "generation_started_at": generation_started_at,
            "generation_delay_seconds": None,
            "publication_delay_seconds": None,
            "missed_checkpoints_24h": None,
        },
    }


def nullable_float(value) -> float | None:
    """Parse a finite number without turning missing market data into zero."""
    try:
        if value in (None, "", "-"):
            return None
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def nullable_product(value, multiplier: float) -> float | None:
    parsed = nullable_float(value)
    return parsed * multiplier if parsed is not None else None


def dual_low_input_from_quote(quote: dict) -> dict:
    """Normalize one A-share quote to the supplied model's documented units."""
    fundamentals = quote.get("fundamentals") or {}
    name = str(quote.get("name") or "")
    return {
        "code": str(quote.get("code") or ""),
        "name": name,
        "isST": bool(re.search(r"(?:^|\*)ST", name, re.IGNORECASE)),
        "amount": nullable_product(quote.get("amount_wan_raw", quote.get("amount_wan")), 10_000),
        "peRatio": nullable_float(fundamentals.get("pe_ttm")),
        "pbRatio": nullable_float(fundamentals.get("pb")),
        "totalMarketCap": nullable_product(fundamentals.get("total_mcap_yi"), 100_000_000),
        "price": nullable_float(quote.get("price")),
        "changePct": nullable_float(quote.get("change_pct")),
        "volumeRatio": nullable_float(quote.get("vol_ratio")),
        "turnoverRate": nullable_float(quote.get("turnover_pct")),
    }


def dual_low_unavailable(market_key: str, reason_code: str) -> dict:
    applicable = market_key == "a_share"
    return {
        "status": "unavailable" if applicable else "not_applicable",
        "model_id": DUAL_LOW_MODEL_ID,
        "strategy_id": DUAL_LOW_STRATEGY_ID,
        "mode": "shadow_overlay",
        "market": market_key,
        "pool_scope": DUAL_LOW_POOL_SCOPE if applicable else None,
        "reason_code": reason_code,
        "score_as_of": None,
        "rank": None,
        "rank_universe_size": None,
        "rank_percentile": None,
        "base_score": None,
        "blended_score": None,
        "final_score": None,
        "factor_scores": {},
        "contributions": {},
        "risk_points": None,
        "risk_penalty": None,
        "risk_level": None,
        "risk_flags": [],
        "portfolio_penalty": None,
        "portfolio_penalty_enabled": False,
        "filter_reasons": [],
        "missing_fields": [],
        "interpretation": "数据不足" if applicable else "暂不适用",
        "participates_in_decision": False,
    }


def _dual_low_missing_fields(reasons: list[dict]) -> list[str]:
    fields = []
    for reason in reasons:
        match = re.match(r"^validation\.([A-Za-z0-9_]+)\.invalid$", str(reason.get("code") or ""))
        if match and match.group(1) not in fields:
            fields.append(match.group(1))
    return fields


def _dual_low_ranked_analysis(row: dict, eligible_count: int, score_as_of: str | None) -> dict:
    rank = max(1, int(safe_float(row.get("rank"), 1)))
    percentile = 1.0 if eligible_count <= 1 else (eligible_count - rank) / (eligible_count - 1)
    final_score = round(safe_float(row.get("finalScore")), 2)
    if percentile >= 0.8 and final_score >= 65:
        interpretation = "双低优先"
    elif final_score >= 55:
        interpretation = "双低观察"
    else:
        interpretation = "双低一般"
    return {
        "status": "ranked",
        "model_id": DUAL_LOW_MODEL_ID,
        "strategy_id": DUAL_LOW_STRATEGY_ID,
        "strategy_version": "1.2-js.1",
        "package_version": DUAL_LOW_PACKAGE_VERSION,
        "mode": "shadow_overlay",
        "market": "a_share",
        "pool_scope": DUAL_LOW_POOL_SCOPE,
        "score_as_of": score_as_of,
        "rank": rank,
        "rank_universe_size": eligible_count,
        "rank_percentile": round(percentile, 4),
        "base_score": round(safe_float(row.get("baseScore")), 2),
        "blended_score": round(safe_float(row.get("blendedScore")), 2),
        "final_score": final_score,
        "factor_scores": row.get("factorScores") or {},
        "contributions": row.get("contributions") or {},
        "risk_points": round(safe_float(row.get("riskPoints")), 2),
        "risk_penalty": round(safe_float(row.get("riskPenalty")), 2),
        "risk_level": row.get("riskLevel") or "low",
        "risk_flags": row.get("riskFlags") or [],
        "portfolio_penalty": round(safe_float(row.get("portfolioPenalty")), 2),
        "portfolio_penalty_enabled": False,
        "filter_reasons": [],
        "missing_fields": [],
        "explanations": row.get("explanations") or [],
        "interpretation": interpretation,
        "participates_in_decision": False,
    }


def _dual_low_rejected_analysis(row: dict, eligible_count: int, score_as_of: str | None) -> dict:
    reasons = row.get("filterReasons") or []
    missing_fields = _dual_low_missing_fields(reasons)
    interpretation = "数据不足" if missing_fields else "非双低风格"
    return {
        "status": "rejected",
        "model_id": DUAL_LOW_MODEL_ID,
        "strategy_id": DUAL_LOW_STRATEGY_ID,
        "strategy_version": "1.2-js.1",
        "package_version": DUAL_LOW_PACKAGE_VERSION,
        "mode": "shadow_overlay",
        "market": "a_share",
        "pool_scope": DUAL_LOW_POOL_SCOPE,
        "score_as_of": score_as_of,
        "rank": None,
        "rank_universe_size": eligible_count,
        "rank_percentile": None,
        "base_score": None,
        "blended_score": None,
        "final_score": None,
        "factor_scores": {},
        "contributions": {},
        "risk_points": None,
        "risk_penalty": None,
        "risk_level": None,
        "risk_flags": [],
        "portfolio_penalty": None,
        "portfolio_penalty_enabled": False,
        "filter_reasons": reasons,
        "missing_fields": missing_fields,
        "interpretation": interpretation,
        "participates_in_decision": False,
    }


def _validate_dual_low_payload(payload: dict, stocks: list[dict]) -> None:
    if payload.get("modelId") != DUAL_LOW_MODEL_ID:
        raise ValueError("unexpected dual-low model id")
    if payload.get("packageVersion") != DUAL_LOW_PACKAGE_VERSION:
        raise ValueError("unexpected dual-low package version")
    strategy = payload.get("strategy") or {}
    if strategy.get("id") != DUAL_LOW_STRATEGY_ID or not strategy.get("version"):
        raise ValueError("unexpected dual-low strategy")
    input_count = int(safe_float(payload.get("inputCount"), -1))
    eligible_count = int(safe_float(payload.get("eligibleCount"), -1))
    rejected_count = int(safe_float(payload.get("rejectedCount"), -1))
    ranked = payload.get("ranked")
    rejected = payload.get("rejected")
    if not isinstance(ranked, list) or not isinstance(rejected, list):
        raise ValueError("dual-low result arrays are missing")
    if input_count != len(stocks) or eligible_count < 0 or rejected_count < 0:
        raise ValueError("dual-low counts do not match input")
    if eligible_count + rejected_count != input_count:
        raise ValueError("dual-low eligible and rejected counts do not add up")
    if len(ranked) != eligible_count or len(rejected) != rejected_count:
        raise ValueError("dual-low result lengths do not match counts")
    input_codes = [str(stock.get("code") or "") for stock in stocks]
    output_codes = [str(row.get("code") or "") for row in [*ranked, *rejected]]
    if len(output_codes) != len(set(output_codes)) or set(output_codes) != set(input_codes):
        raise ValueError("dual-low output codes do not match input")
    if sorted(int(safe_float(row.get("rank"), -1)) for row in ranked) != list(range(1, eligible_count + 1)):
        raise ValueError("dual-low ranks are not continuous")
    for row in ranked:
        factor_scores = row.get("factorScores") or {}
        contributions = row.get("contributions") or {}
        if set(factor_scores) != set(DUAL_LOW_FACTOR_KEYS) or set(contributions) != set(DUAL_LOW_FACTOR_KEYS):
            raise ValueError("dual-low factor keys are invalid")
        score_values = [
            row.get("baseScore"),
            row.get("blendedScore"),
            row.get("finalScore"),
            *factor_scores.values(),
        ]
        if any(nullable_float(value) is None or not 0 <= float(value) <= 100 for value in score_values):
            raise ValueError("dual-low score is outside 0-100")
        contribution_values = [nullable_float(value) for value in contributions.values()]
        if any(value is None for value in contribution_values):
            raise ValueError("dual-low contribution is invalid")
        base_score = float(row["baseScore"])
        if abs(sum(value for value in contribution_values if value is not None) - base_score) > 0.03:
            raise ValueError("dual-low contributions do not sum to base score")
        blended_score = float(row["blendedScore"])
        risk_penalty = nullable_float(row.get("riskPenalty"))
        portfolio_penalty = nullable_float(row.get("portfolioPenalty"))
        if risk_penalty is None or portfolio_penalty is None:
            raise ValueError("dual-low penalties are invalid")
        expected_final = min(max(blended_score - risk_penalty - portfolio_penalty, 0), 100)
        if abs(expected_final - float(row["finalScore"])) > 0.03:
            raise ValueError("dual-low final score arithmetic is invalid")


def run_dual_low_analysis(quotes: list[dict]) -> dict:
    """Run the supplied batch model once; failure never blocks the active selector."""
    unique_quotes: list[dict] = []
    seen_codes: set[str] = set()
    for quote in quotes:
        code = str((quote or {}).get("code") or "")
        if not code or code in seen_codes:
            continue
        seen_codes.add(code)
        unique_quotes.append(quote)
    stocks = [dual_low_input_from_quote(quote) for quote in unique_quotes]
    score_as_of_by_code = {
        str(quote.get("code") or ""): (quote.get("realtime") or {}).get("source_as_of")
        for quote in unique_quotes
    }
    source_times = sorted(value for value in score_as_of_by_code.values() if value)
    required_fields = ("amount", "peRatio", "pbRatio", "totalMarketCap", "price", "changePct")
    complete_count = sum(
        1 for stock in stocks if all(nullable_float(stock.get(field)) is not None for field in required_fields)
    )
    optional_fields = (
        "volumeRatio",
        "turnoverRate",
        "change60d",
        "macdStatus",
        "rsiStatus",
        "volatility20dPct",
        "maxDrawdown20dPct",
        "atr20Pct",
        "dailyQualityScore",
    )
    optional_coverage = {
        field: sum(1 for stock in stocks if stock.get(field) not in (None, ""))
        for field in optional_fields
    }
    base_metadata = {
        "model_id": DUAL_LOW_MODEL_ID,
        "package_version": DUAL_LOW_PACKAGE_VERSION,
        "strategy_id": DUAL_LOW_STRATEGY_ID,
        "mode": "shadow_overlay",
        "supported_markets": ["a_share"],
        "pool_scope": DUAL_LOW_POOL_SCOPE,
        "score_as_of": source_times[-1] if source_times else None,
        "source_as_of_min": source_times[0] if source_times else None,
        "source_as_of_max": source_times[-1] if source_times else None,
        "raw_pool_count": len(quotes),
        "quote_pool_count": len(stocks),
        "input_profile": "quote_valuation_core_v1",
        "required_field_coverage": {
            "complete_count": complete_count,
            "input_count": len(stocks),
            "ratio": round(complete_count / len(stocks), 4) if stocks else 0,
        },
        "optional_factor_coverage": optional_coverage,
        "warnings": [
            "60日涨跌、MACD、RSI、20日波动率、回撤、ATR和日线质量尚未接入；相关可选项使用模型中性回退。"
        ],
        "participates_in_decision": False,
        "portfolio_penalty_enabled": False,
    }
    try:
        completed = subprocess.run(
            ["node", str(DUAL_LOW_BRIDGE)],
            cwd=ROOT,
            input=json.dumps({"stocks": stocks}, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        payload = json.loads(completed.stdout)
        _validate_dual_low_payload(payload, stocks)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, TypeError, ValueError):
        unavailable = {}
        for stock in stocks:
            code = stock.get("code")
            if not code:
                continue
            item = dual_low_unavailable("a_share", "MODEL_EXECUTION_FAILED")
            item["score_as_of"] = score_as_of_by_code.get(code)
            unavailable[code] = item
        return {
            "metadata": {
                **base_metadata,
                "status": "unavailable",
                "reason_code": "MODEL_EXECUTION_FAILED",
                "input_count": len(stocks),
                "eligible_count": None,
                "rejected_count": None,
                "rank_universe_size": None,
                "top_ranked": [],
                "rejection_breakdown": [],
            },
            "by_code": unavailable,
        }

    eligible_count = int(safe_float(payload.get("eligibleCount")))
    by_code: dict[str, dict] = {}
    for row in payload.get("ranked") or []:
        code = str(row.get("code") or "")
        if code:
            by_code[code] = _dual_low_ranked_analysis(row, eligible_count, score_as_of_by_code.get(code))
    for row in payload.get("rejected") or []:
        code = str(row.get("code") or "")
        if code:
            by_code[code] = _dual_low_rejected_analysis(row, eligible_count, score_as_of_by_code.get(code))
    for stock in stocks:
        code = stock.get("code")
        if code and code not in by_code:
            missing = dual_low_unavailable("a_share", "MODEL_RESULT_MISSING")
            missing["score_as_of"] = score_as_of_by_code.get(code)
            by_code[code] = missing
    rejection_counts: dict[str, int] = {}
    for row in payload.get("rejected") or []:
        for reason in row.get("filterReasons") or []:
            reason_code = str(reason.get("code") or "unknown")
            rejection_counts[reason_code] = rejection_counts.get(reason_code, 0) + 1
    top_ranked = [
        {
            "code": str(row.get("code") or ""),
            "name": row.get("name"),
            "rank": int(safe_float(row.get("rank"))),
            "final_score": round(safe_float(row.get("finalScore")), 2),
            "risk_level": row.get("riskLevel") or "low",
        }
        for row in (payload.get("ranked") or [])[:5]
    ]
    return {
        "metadata": {
            **base_metadata,
            "status": "available",
            "input_count": int(safe_float(payload.get("inputCount"))),
            "eligible_count": eligible_count,
            "rejected_count": int(safe_float(payload.get("rejectedCount"))),
            "rank_universe_size": eligible_count,
            "strategy_version": (payload.get("strategy") or {}).get("version"),
            "top_ranked": top_ranked,
            "rejection_breakdown": [
                {"code": code, "count": count}
                for code, count in sorted(rejection_counts.items(), key=lambda item: (-item[1], item[0]))
            ],
        },
        "by_code": by_code,
    }


def attach_dual_low_analysis(candidate: dict, analysis: dict | None, market_key: str) -> dict:
    projects = candidate.setdefault("analysis_projects", {})
    if analysis is not None:
        projects["dual_low"] = dict(analysis)
    elif "dual_low" not in projects:
        reason = "SNAPSHOT_MODEL_NOT_RUN" if market_key == "a_share" else "MARKET_STRATEGY_NOT_CONFIGURED"
        projects["dual_low"] = dual_low_unavailable(market_key, reason)
    return candidate


def parse_cn_quote_timestamp(value) -> str | None:
    match = re.match(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", str(value or ""))
    if not match:
        return None
    try:
        moment = dt.datetime(*(int(part) for part in match.groups()), tzinfo=CN_TZ)
    except ValueError:
        return None
    return moment.isoformat(timespec="seconds")


def a_share_board(code: str) -> str | None:
    """Map a supported mainland A-share code to its trading board."""
    normalized = str(code or "").strip()
    if not re.fullmatch(r"\d{6}", normalized):
        return None
    if normalized.startswith(("600", "601", "603", "605")):
        return "sh_main"
    if normalized.startswith(("000", "001", "002", "003")):
        return "sz_main"
    if normalized.startswith(("300", "301")):
        return "chinext"
    if normalized.startswith(("688", "689")):
        return "star"
    return None


def broad_recall_routes(row: dict) -> list[str]:
    """Classify an admitted broad-market row without using valuation as a gate."""
    routes = ["liquidity"]
    change_pct = safe_float(row.get("broad_change_pct", row.get("change_pct")))
    routes.append("momentum" if change_pct >= 0.8 else "pullback")
    if safe_float(row.get("broad_turnover_pct", row.get("turnover_pct"))) >= 4.0:
        routes.append("activity")
    return routes


def _route_priority(route: str) -> int:
    return {
        "event": 0,
        "momentum": 1,
        "liquidity": 2,
        "pullback": 3,
        "activity": 4,
        "history": 5,
        "curated": 6,
        "legacy": 7,
    }.get(route, 99)


def _recall_routes_from_row(row: dict, market_key: str = "a_share") -> list[dict]:
    existing = ((row.get("candidate_lineage") or {}).get("recall_routes") or [])
    if existing:
        return [dict(item) for item in existing]

    explicit = row.get("recall_route")
    explicit_many = row.get("recall_routes") or []
    source = str(row.get("source") or "")
    if explicit:
        route_names = [str(explicit)]
    elif explicit_many:
        route_names = [str(item) for item in explicit_many]
    elif source in {"ths", "ths_event", "announcement", "official_announcement"}:
        route_names = ["event"]
    elif source == "eastmoney_broad":
        route_names = broad_recall_routes(row)
    elif source == "cached_history_pool":
        route_names = ["history"]
    elif market_key in ("hk", "us"):
        route_names = ["curated"]
        source = source or "repository_universe"
    else:
        route_names = ["legacy"]
        source = source or "legacy_candidate"

    observed_at = row.get("observed_at") or row.get("updated_at")
    published_at = row.get("published_at")
    url = row.get("url") or row.get("source_url")
    evidence_status = "verified" if published_at and url else "partial"
    records = []
    for route in route_names:
        record = {
            "route": route,
            "source": source or None,
            "reason": row.get("reason") or row.get("reason_tags") or None,
            "published_at": published_at,
            "observed_at": observed_at,
            "url": url,
            "evidence_status": evidence_status,
        }
        if row.get("recall_metrics"):
            record["metrics"] = dict(row["recall_metrics"])
        if route == "history":
            record.update(
                {
                    "history_signal_date": row.get("history_signal_date"),
                    "age_trade_weekdays": row.get("history_age_trade_weekdays"),
                    "decay_weight": row.get("history_decay_weight"),
                }
            )
        records.append(record)
    return records


def _dedupe_recall_routes(routes: list[dict]) -> list[dict]:
    unique: dict[tuple, dict] = {}
    for item in routes:
        key = (
            item.get("route"),
            item.get("source"),
            item.get("reason"),
            item.get("published_at"),
            item.get("url"),
        )
        unique.setdefault(key, dict(item))
    return sorted(unique.values(), key=lambda item: (_route_priority(str(item.get("route") or "")), str(item.get("source") or "")))


def ensure_candidate_lineage(candidate: dict, market_key: str) -> dict:
    code = str(candidate.get("code") or candidate.get("symbol") or "")
    lineage = dict(candidate.get("candidate_lineage") or {})
    routes = _dedupe_recall_routes(
        [
            *_recall_routes_from_row(candidate, market_key),
            *((lineage.get("recall_routes") or [])),
        ]
    )
    route_names = list(dict.fromkeys(str(item.get("route") or "legacy") for item in routes))
    observed = sorted(str(item.get("observed_at")) for item in routes if item.get("observed_at"))
    origin = lineage.get("universe_origin")
    if not origin:
        origin = "curated_static" if market_key in ("hk", "us") else "dynamic_snapshot"
    lineage.update(
        {
            "candidate_id": lineage.get("candidate_id") or f"{market_key}:{code}",
            "universe_origin": origin,
            "recall_routes": routes,
            "route_count": len(route_names),
            "primary_route": min(route_names, key=_route_priority) if route_names else "legacy",
            "first_seen_at": lineage.get("first_seen_at") or (observed[0] if observed else None),
            "last_seen_at": lineage.get("last_seen_at") or (observed[-1] if observed else None),
        }
    )
    candidate["candidate_lineage"] = lineage
    return lineage


def trade_weekday_age(signal_date: str, as_of: dt.date) -> int | None:
    try:
        observed = dt.date.fromisoformat(str(signal_date))
    except (TypeError, ValueError):
        return None
    if observed > as_of:
        return None
    age = 0
    cursor = observed
    while cursor < as_of:
        cursor += dt.timedelta(days=1)
        if cursor.weekday() < 5:
            age += 1
    return age


def is_history_candidate_fresh(signal_date: str, as_of: dt.date, max_age_trade_weekdays: int = 5) -> bool:
    age = trade_weekday_age(signal_date, as_of)
    if age is None:
        return False
    return age < max_age_trade_weekdays


def classify_market_regime(market_key: str, market: dict, candidates: list[dict]) -> dict:
    """Return an explainable prior; it is deliberately not a trained probability."""
    state = "unknown"
    warnings: list[str] = []
    evidence: list[str] = []
    rule_strength = 0.0

    explicit = market.get("regime") or market.get("state")
    if explicit in V2_REGIME_WEIGHTS:
        state = str(explicit)
        rule_strength = 1.0
        evidence.append("使用市场上下文提供的显式状态")
    elif market_key == "a_share":
        risk = market.get("risk")
        index_items = market.get("items") or []
        changes = [safe_float(item.get("change_pct")) for item in index_items if item.get("change_pct") is not None]
        average_change = mean(changes) if changes else 0.0
        if risk == "high":
            state = "risk_off"
            rule_strength = 0.9
            evidence.append("A股主要指数触发高风险规则")
        elif changes and max(abs(item) for item in changes) >= 2.5:
            state = "high_vol"
            rule_strength = 0.75
            evidence.append("主要指数单日波动达到高波动阈值")
        elif risk == "normal" and changes and average_change >= 0.6:
            state = "trend_risk_on"
            rule_strength = 0.7
            evidence.append("主要指数多数偏强")
        elif risk in {"normal", "medium"} and changes:
            state = "range"
            rule_strength = 0.6
            evidence.append("现有指数规则未触发趋势或高风险状态")
        else:
            warnings.append("A股市场基准数据不足")
    else:
        warnings.append(f"{market_key} 市场基准数据不足，使用未知状态先验")

    if state == "unknown" and not warnings:
        warnings.append("市场基准数据不足")
    return {
        "state": state,
        "rule_strength": round(rule_strength, 2),
        "effective_weights": dict(V2_REGIME_WEIGHTS[state]),
        "weights_version": V2_WEIGHTS_VERSION,
        "evidence": evidence,
        "warnings": warnings,
    }


def _feature(feature_id: str, value, score: float, evidence: str, used: bool = True) -> dict:
    return {
        "feature_id": feature_id,
        "value": value,
        "score": round(clamp(score, 0, 100), 2),
        "used_in_score": bool(used),
        "availability": "available" if used else "missing",
        "evidence": evidence,
    }


def _feature_group(features: list[dict], weight: float) -> dict:
    used = [item for item in features if item.get("used_in_score")]
    score = mean([safe_float(item.get("score")) for item in used]) if used else 0.0
    return {
        "score": round(score, 2),
        "weight": round(weight, 4),
        "contribution": round(score * weight, 2),
        "availability": "available" if used else "missing",
        "features": features,
    }


def build_factor_groups(candidate: dict, weights: dict) -> dict:
    lineage = candidate.get("candidate_lineage") or {}
    recall_routes = lineage.get("recall_routes") or []
    event_routes = [item for item in recall_routes if item.get("route") == "event"]
    event_score = 82 if event_routes else 0
    event_features = [
        _feature(
            "event.recall_evidence",
            len(event_routes) if event_routes else None,
            event_score,
            "事件来源链存在" if event_routes else "没有结构化事件来源；旧题材文本不参与V2事件计分",
            used=bool(event_routes),
        )
    ]

    chan_metrics = ((candidate.get("chan") or {}).get("metrics") or {})
    setup_flags = chan_metrics.get("setup_flags") or candidate.get("setup_flags") or []
    technical_features = [
        _feature(
            "technical.setup_confirmation",
            list(setup_flags),
            88 if setup_flags else 32,
            "二买/三买或回踩确认" if setup_flags else "没有明确买点确认",
        )
    ]
    if "distance_ma20_pct" in chan_metrics or "distance_ma10_pct" in chan_metrics:
        distance_ma20 = safe_float(chan_metrics.get("distance_ma20_pct"))
        distance_ma10 = safe_float(chan_metrics.get("distance_ma10_pct"))
        if distance_ma20 >= 0 and -2 <= distance_ma10 <= 6:
            trend_score = 82
        elif distance_ma20 >= -3 and distance_ma10 <= 10:
            trend_score = 62
        else:
            trend_score = 28
        technical_features.append(
            _feature(
                "technical.ma_structure",
                {"distance_ma10_pct": distance_ma10, "distance_ma20_pct": distance_ma20},
                trend_score,
                "均线距离只在技术组计分一次",
            )
        )
    else:
        technical_features.append(_feature("technical.ma_structure", None, 50, "缺少均线结构", used=False))

    if "pct_5d" in chan_metrics:
        pct_5d = safe_float(chan_metrics.get("pct_5d"))
        momentum_score = 78 if -3 <= pct_5d <= 12 else 48 if pct_5d <= 18 else 22
        technical_features.append(
            _feature("technical.return_5d_health", pct_5d, momentum_score, "5日涨幅只在技术组计分一次")
        )
    else:
        technical_features.append(_feature("technical.return_5d_health", None, 50, "缺少5日涨幅", used=False))

    themes = candidate.get("theme_tags") or []
    role = ((candidate.get("serenity") or {}).get("role") or candidate.get("role") or "")
    industry_features = [
        _feature(
            "industry.theme_relevance",
            list(themes),
            35 + min(len(themes), 5) * 10,
            "保留旧题材标签，但不重复叠加旧方法论总分",
            used=bool(themes),
        ),
        _feature(
            "industry.role_specificity",
            role or None,
            68 if role else 50,
            "Serenity产业链角色" if role else "缺少产业链角色",
            used=bool(role),
        ),
    ]

    amount_yi = safe_float(candidate.get("amount_yi"))
    market_liquidity_percentile = candidate.get("market_liquidity_percentile")
    has_market_liquidity_percentile = _finite_number(market_liquidity_percentile)
    turnover_pct = safe_float(candidate.get("turnover_pct"))
    vol_ratio = safe_float(candidate.get("vol_ratio"))
    dragon_net = safe_float(candidate.get("dragon_net_wan"))
    liquidity_features = [
        _feature(
            "liquidity.amount",
            (
                {"market_percentile": round(safe_float(market_liquidity_percentile), 4), "currency": candidate.get("amount_currency")}
                if has_market_liquidity_percentile
                else amount_yi if amount_yi else None
            ),
            (
                35 + safe_float(market_liquidity_percentile) * 60
                if has_market_liquidity_percentile
                else 82 if amount_yi >= 10 else 68 if amount_yi >= 3 else 35
            ),
            "港美用本轮市场内成交额分位；A股用亿元成交额"
            if has_market_liquidity_percentile
            else "成交额只在流动性组计分一次",
            used=has_market_liquidity_percentile or amount_yi > 0,
        ),
        _feature(
            "liquidity.turnover",
            turnover_pct if turnover_pct else None,
            78 if 1 <= turnover_pct <= 18 else 42,
            "换手率只在流动性组计分一次",
            used=turnover_pct > 0,
        ),
        _feature(
            "liquidity.volume_ratio",
            vol_ratio if vol_ratio else None,
            80 if 0.75 <= vol_ratio <= 2.8 else 35 if vol_ratio > 3.5 else 55,
            "量比只在流动性组计分一次",
            used=vol_ratio > 0,
        ),
        _feature(
            "flow.dragon_tiger_net",
            dragon_net if dragon_net else None,
            80 if dragon_net > 0 else 35,
            "龙虎榜净流入" if dragon_net > 0 else "无龙虎榜资金证据",
            used=dragon_net != 0,
        ),
    ]

    dimensions = ((((candidate.get("serenity") or {}).get("alpha_profile") or {}).get("dimensions")) or {})
    dimension_values = [safe_float(value) for value in dimensions.values() if value is not None]
    quality_features = [
        _feature(
            "quality.serenity_alpha_prior",
            dict(dimensions) if dimensions else None,
            mean(dimension_values) * 20 if dimension_values else 50,
            "Serenity五维作为研究先验，不解释为财务实测值",
            used=bool(dimension_values),
        )
    ]
    market_cap_percentile = candidate.get("market_cap_percentile")
    if _finite_number(market_cap_percentile):
        quality_features.append(
            _feature(
                "quality.market_cap_percentile",
                {
                    "market_percentile": round(safe_float(market_cap_percentile), 4),
                    "currency": candidate.get("amount_currency"),
                },
                35 + safe_float(market_cap_percentile) * 55,
                "本轮动态候选池内市值分位，不跨币种直接比金额",
            )
        )
    financing_warnings = [item for item in (candidate.get("risk_flags") or []) if "稀释" in item or "融资" in item]
    quality_features.append(
        _feature(
            "quality.financing_warning",
            financing_warnings or None,
            25 if financing_warnings else 60,
            "融资/稀释风险文本" if financing_warnings else "没有结构化融资数据",
            used=bool(financing_warnings),
        )
    )

    raw_groups = {
        "event": event_features,
        "technical": technical_features,
        "industry": industry_features,
        "liquidity_flow": liquidity_features,
        "quality": quality_features,
    }
    return {name: _feature_group(features, safe_float(weights.get(name))) for name, features in raw_groups.items()}


def legacy_score_contract(candidate: dict) -> dict:
    legacy_complete = not (
        candidate.get("legacy_complete") is False
        or candidate.get("score_tier") == "technical_only"
    )
    recommendation_degree = candidate.get("recommendation_degree")
    if recommendation_degree is None:
        recommendation_degree = candidate.get("confidence")
    return {
        "active": legacy_complete,
        "complete": legacy_complete,
        "score": candidate.get("score") if legacy_complete else None,
        "recommendation_degree": recommendation_degree if legacy_complete else None,
        "components": {
            "preliminary": safe_float(candidate.get("pre_score")),
            "chan": safe_float(candidate.get("chan_score")),
            "czsc": safe_float(candidate.get("czsc_score")),
            "serenity": safe_float(candidate.get("serenity_score")) if legacy_complete else None,
            "uzi": safe_float(candidate.get("uzi_score")) if legacy_complete else None,
            "uzi_panel": safe_float(candidate.get("uzi_panel_score")) if legacy_complete else None,
        },
        "reason_code": None if legacy_complete else "LEGACY_DEEP_SCORE_NOT_RUN",
    }


def build_v2_shadow(candidate: dict, market_key: str, market: dict) -> dict:
    ensure_candidate_lineage(candidate, market_key)
    regime = classify_market_regime(market_key, market, [candidate])
    groups = build_factor_groups(candidate, regime["effective_weights"])
    score = round(sum(safe_float(group.get("contribution")) for group in groups.values()), 2)
    positive = sorted(groups.items(), key=lambda item: item[1]["contribution"], reverse=True)[:3]
    return {
        "mode": "shadow",
        "rule_score": score,
        "factor_groups": groups,
        "market_regime": regime["state"],
        "regime": regime,
        "weights_version": V2_WEIGHTS_VERSION,
        "explanation": {
            "why_recalled": [item.get("reason") for item in candidate["candidate_lineage"]["recall_routes"] if item.get("reason")],
            "leading_groups": [{"group": name, "contribution": value["contribution"]} for name, value in positive],
            "note": "V2为影子排序，不替代当前Legacy推荐决策。",
        },
    }


def assess_data_quality(candidate: dict, market_key: str, market: dict) -> dict:
    realtime = candidate.get("realtime") or {}
    price = safe_float(candidate.get("entry_price") or candidate.get("price"))
    kline_count = len(candidate.get("kline") or [])
    lineage_ok = bool(((candidate.get("candidate_lineage") or {}).get("recall_routes") or []))
    market_ok = (
        bool(market.get("risk") in {"normal", "medium", "high"} and market.get("items"))
        if market_key == "a_share"
        else bool(market.get("benchmarks"))
    )
    quote_state = (
        "stale"
        if realtime.get("stale")
        else "fresh"
        if price > 0 and realtime.get("source_as_of")
        else "available"
        if price > 0
        else "missing"
    )
    inputs = [
        {
            "id": "quote",
            "state": quote_state,
            "required": True,
            "source": realtime.get("source"),
            "source_as_of": realtime.get("source_as_of"),
            "fetched_at": realtime.get("fetched_at") or realtime.get("updated_at"),
        },
        {"id": "kline", "state": "fresh" if kline_count >= 32 else "missing", "required": True, "samples": kline_count},
        {"id": "market", "state": "fresh" if market_ok else "missing", "required": False},
        {"id": "lineage", "state": "fresh" if lineage_ok else "missing", "required": False},
    ]
    weights = {"quote": 0.40, "kline": 0.35, "market": 0.15, "lineage": 0.10}
    state_value = {"fresh": 1.0, "available": 0.7, "stale": 0.0, "missing": 0.0}
    score = round(sum(weights[item["id"]] * state_value[item["state"]] for item in inputs) * 100)
    complete_ratio = round(sum(1 for item in inputs if item["state"] == "fresh") / len(inputs), 2)
    missing = [item["id"] for item in inputs if item["state"] == "missing"]
    partial = [item["id"] for item in inputs if item["state"] == "available"]
    stale = [item["id"] for item in inputs if item["state"] == "stale"]
    warnings = []
    if price > 0 and not realtime.get("source_as_of"):
        warnings.append("行情仅记录抓取时间，缺少数据源真实时间，不能证明秒级新鲜度")
    if not market_ok:
        warnings.append("市场基准数据不足，V2使用保守先验")
    status = "complete" if score == 100 else "partial" if score >= 50 else "degraded"
    return {
        "score": score,
        "status": status,
        "complete_ratio": complete_ratio,
        "source_as_of": realtime.get("source_as_of"),
        "fetched_at": realtime.get("fetched_at") or realtime.get("updated_at"),
        "inputs": inputs,
        "missing": missing,
        "partial": partial,
        "stale": stale,
        "warnings": warnings,
    }


def _dedupe_risk_items(items: list[dict]) -> list[dict]:
    unique: dict[str, dict] = {}
    for item in items:
        code = str(item.get("code") or "UNKNOWN_RISK")
        if code not in unique or item.get("severity") == "hard":
            unique[code] = item
    return list(unique.values())


def build_risk_items(candidate: dict, quality: dict) -> list[dict]:
    items: list[dict] = []
    price = safe_float(candidate.get("entry_price") or candidate.get("price"))
    if price <= 0:
        items.append({"code": "INVALID_PRICE", "severity": "hard", "evidence": "entry_price <= 0"})
    if len(candidate.get("kline") or []) < 32:
        items.append({"code": "KLINE_INCOMPLETE", "severity": "hard", "evidence": "kline samples < 32"})
    name = str(candidate.get("name") or "").upper()
    trade_status = str(candidate.get("trade_status") or "").lower()
    if candidate.get("suspended") or trade_status in {"suspended", "halted"}:
        items.append({"code": "SUSPENDED", "severity": "hard", "evidence": trade_status or "suspended=true"})
    if candidate.get("technical_screen_eligible") is False:
        items.append(
            {
                "code": "SECURITY_NOT_DEEP_RESEARCH_ELIGIBLE",
                "severity": "hard",
                "evidence": "A-share tradability screen rejected the security",
            }
        )
    if "退市" in name or candidate.get("delisting"):
        items.append({"code": "DELISTING", "severity": "hard", "evidence": candidate.get("name")})
    realtime = candidate.get("realtime") or {}
    if "quote" in quality.get("stale", []):
        items.append({"code": "STALE_QUOTE", "severity": "hard", "evidence": quality.get("source_as_of")})

    metrics = ((candidate.get("chan") or {}).get("metrics") or {})
    if not (metrics.get("setup_flags") or candidate.get("setup_flags")):
        items.append({"code": "SETUP_MISSING", "severity": "warning", "evidence": "no second_buy/third_buy"})
    distance_ma10 = safe_float(metrics.get("distance_ma10_pct"))
    if distance_ma10 > 10:
        items.append({"code": "MA10_DISTANCE", "severity": "warning", "metric": distance_ma10, "threshold": 10})
    pct_5d = safe_float(metrics.get("pct_5d"))
    if pct_5d > 18:
        items.append({"code": "MOMENTUM_OVERHEAT_5D", "severity": "warning", "metric": pct_5d, "threshold": 18})
    vol_ratio = safe_float(candidate.get("vol_ratio"))
    if vol_ratio > 3.5:
        items.append({"code": "ABNORMAL_VOLUME", "severity": "warning", "metric": vol_ratio, "threshold": 3.5})
    if safe_float(candidate.get("amount_yi")) and safe_float(candidate.get("amount_yi")) < 2.5:
        items.append({"code": "LOW_LIQUIDITY", "severity": "warning", "metric": candidate.get("amount_yi"), "threshold": 2.5})
    return _dedupe_risk_items(items)


def evaluate_decision_gates(candidate: dict, quality: dict, risk_items: list[dict] | None = None) -> list[dict]:
    risk_items = risk_items or build_risk_items(candidate, quality)
    hard_codes = {item["code"] for item in risk_items if item.get("severity") == "hard"}
    price = safe_float(candidate.get("entry_price") or candidate.get("price"))
    kline_count = len(candidate.get("kline") or [])
    tradability_codes = {"SUSPENDED", "DELISTING", "SECURITY_NOT_DEEP_RESEARCH_ELIGIBLE"}
    return [
        {
            "id": "quote_valid",
            "status": "PASS" if price > 0 else "BLOCK",
            "measured": price,
            "reason": "有效买入参考价" if price > 0 else "缺少有效买入参考价",
        },
        {
            "id": "kline_complete",
            "status": "PASS" if kline_count >= 32 else "BLOCK",
            "measured": kline_count,
            "threshold": 32,
            "reason": "结构评分样本充足" if kline_count >= 32 else "结构评分K线不足",
        },
        {
            "id": "tradability",
            "status": "BLOCK" if hard_codes & tradability_codes else "PASS",
            "reason": "证券可交易性或深研准入未通过" if hard_codes & tradability_codes else "未发现明确停牌/退市状态",
        },
        {
            "id": "quote_freshness",
            "status": "BLOCK" if "STALE_QUOTE" in hard_codes else "WARN" if not quality.get("source_as_of") else "PASS",
            "reason": "行情时间戳未覆盖最近交易时段" if "STALE_QUOTE" in hard_codes else "缺少数据源真实时间" if not quality.get("source_as_of") else "数据源时间可验证",
        },
        {
            "id": "data_coverage",
            "status": "PASS" if quality.get("status") == "complete" else "WARN",
            "measured": quality.get("score"),
            "threshold": 100,
            "reason": "V2证据完整" if quality.get("status") == "complete" else "V2部分证据缺失；Legacy决策仍保持生效",
        },
    ]


def attach_candidate_v2(candidate: dict, market_key: str, market: dict) -> dict:
    previous_rank = {
        key: (candidate.get("v2") or {}).get(key)
        for key in ("rank", "rank_percentile", "rank_score", "rank_scope", "rank_universe_size")
        if (candidate.get("v2") or {}).get(key) is not None
    }
    candidate["market_key"] = candidate.get("market_key") or market_key
    attach_horizon_ranges(candidate, market_key)
    ensure_candidate_lineage(candidate, market_key)
    candidate["legacy"] = legacy_score_contract(candidate)
    candidate["v2"] = build_v2_shadow(candidate, market_key, market)
    candidate["v2"].update(previous_rank)
    quality = assess_data_quality(candidate, market_key, market)
    risk_items = build_risk_items(candidate, quality)
    candidate["data_quality"] = quality
    candidate["risk_items"] = risk_items
    candidate["decision_gates"] = evaluate_decision_gates(candidate, quality, risk_items)
    candidate["execution_state"] = "BLOCKED" if any(item["status"] == "BLOCK" for item in candidate["decision_gates"]) else "CANDIDATE"
    attach_dual_low_analysis(candidate, None, market_key)
    return candidate


def enrich_market_candidates(candidates: list[dict], market_key: str, market: dict) -> list[dict]:
    already_ranked = bool(candidates) and all(
        (candidate.get("v2") or {}).get("rank") is not None
        and (candidate.get("v2") or {}).get("rank_universe_size") is not None
        for candidate in candidates
    )
    for candidate in candidates:
        attach_candidate_v2(candidate, market_key, market)
    if already_ranked:
        return candidates
    ranked = sorted(
        enumerate(candidates),
        key=lambda item: (-safe_float((item[1].get("v2") or {}).get("rule_score")), item[0], str(item[1].get("code") or "")),
    )
    count = len(ranked)
    for rank, (_, candidate) in enumerate(ranked, 1):
        percentile = 1.0 if count == 1 else (count - rank) / (count - 1)
        candidate["v2"].update(
            {
                "rank": rank,
                "rank_percentile": round(percentile, 4),
                "rank_score": round(percentile * 100, 2),
                "rank_scope": market_key,
                "rank_universe_size": count,
            }
        )
    return candidates


def _decision_candidates(decision: dict) -> list[dict]:
    rows = [decision.get("primary"), decision.get("blocked_candidate"), *((decision.get("watchlist") or []))]
    result = []
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, dict) or id(row) in seen:
            continue
        seen.add(id(row))
        result.append(row)
    return result


def _section_candidate_pool(section: dict) -> list[dict]:
    """Return the complete in-memory pool, falling back to published Legacy rows."""

    rows = [*((section or {}).get("_candidate_pool") or []), *_decision_candidates((section or {}).get("decision") or {})]
    result: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or row.get("symbol") or "")
        key = code or f"object:{id(row)}"
        if key in seen:
            continue
        seen.add(key)
        result.append(row)
    return result


def _event_id(parts: list) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _parse_iso_moment(value) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=CN_TZ)
    return parsed.astimezone(CN_TZ)


def _automatic_external_event_verified(
    item: dict,
    snapshot: dict,
    *,
    market_key: str | None = None,
    symbol: str | None = None,
) -> bool:
    """Return whether an automatic external event is auditable for this window."""

    if not isinstance(item, dict):
        return False
    pipeline = ((snapshot.get("events") or {}).get("pipeline") or {})
    if (
        event_pipeline is not None
        and pipeline.get("contract_version") == "official-event-pipeline-v1"
        and not event_pipeline.event_is_auditable(item, snapshot, market_key, symbol)
    ):
        return False
    if item.get("event_type") in {"model_signal", "manual_external"}:
        return False
    if item.get("decision_eligible") is not True or str(item.get("ingestion_mode") or "").lower() != "automatic":
        return False
    if str(item.get("evidence_status") or "").lower() not in {"verified", "confirmed"}:
        return False
    if str(item.get("source_tier") or "").lower() not in {"official", "regulatory", "exchange"}:
        return False
    if item.get("revoked_at"):
        return False
    if not item.get("source") or not str(item.get("url") or "").startswith("https://"):
        return False
    event_market = str(item.get("market") or market_key or "").lower()
    hostname = (urllib.parse.urlparse(str(item.get("url") or "")).hostname or "").lower()
    official_hosts = {
        "a_share": ("cninfo.com.cn", "sse.com.cn", "szse.cn"),
        "hk": ("hkexnews.hk", "hkex.com.hk"),
        "us": ("sec.gov",),
    }
    allowed_hosts = official_hosts.get(event_market, ())
    if not allowed_hosts or not any(hostname == host or hostname.endswith(f".{host}") for host in allowed_hosts):
        return False
    if market_key and str(item.get("market") or "").lower() != market_key.lower():
        return False
    if symbol and str(item.get("symbol") or "").lower() != symbol.lower():
        return False

    generated = _parse_iso_moment(snapshot.get("generated_at"))
    published = _parse_iso_moment(item.get("published_at"))
    effective = _parse_iso_moment(item.get("effective_at"))
    forecast_end_text = ((snapshot.get("forecast_end_dates") or {}).get(market_key) if market_key else None)
    forecast_end_text = forecast_end_text or snapshot.get("forecast_end_date")
    try:
        forecast_end = dt.date.fromisoformat(str(forecast_end_text or ""))
    except ValueError:
        forecast_end = None
    if not generated or not published or not effective or not forecast_end:
        return False
    # A filing published before the generation day can still be the most
    # important evidence for the coming ten-session window.  The old
    # day-boundary check silently ignored prior-day negative filings.
    window_start = generated - dt.timedelta(days=45)
    window_end = dt.datetime.combine(forecast_end, dt.time.max, tzinfo=CN_TZ)
    if published > generated or published < generated - dt.timedelta(days=45):
        return False
    return window_start <= effective <= window_end


def _automatic_event_decision_eligible(
    item: dict,
    snapshot: dict,
    *,
    market_key: str | None = None,
    symbol: str | None = None,
) -> bool:
    if not (
        _automatic_external_event_verified(item, snapshot, market_key=market_key, symbol=symbol)
        and str(item.get("direction") or "").lower() == "positive"
    ):
        return False
    generated = _parse_iso_moment(snapshot.get("generated_at"))
    published = _parse_iso_moment(item.get("released_at") or item.get("published_at"))
    effective = _parse_iso_moment(item.get("effective_at"))
    if not generated or not published or not effective:
        return False
    # Positive catalysts decay quickly; material negatives keep the broader
    # 45-day risk window handled by ``_material_negative_event``.
    return published >= generated - dt.timedelta(days=7) or effective >= generated


def _material_negative_event(
    item: dict,
    snapshot: dict,
    *,
    market_key: str,
    symbol: str,
) -> bool:
    if not _automatic_external_event_verified(item, snapshot, market_key=market_key, symbol=symbol):
        return False
    if str(item.get("direction") or "").lower() != "negative":
        return False
    materiality = str(item.get("materiality") or "").lower()
    return item.get("decision_blocking") is True or materiality in {"high", "critical", "material"}


def _event_pipeline_scan_state(snapshot: dict) -> tuple[bool, dict]:
    events = snapshot.get("events") or {}
    pipeline = events.get("pipeline") or snapshot.get("event_pipeline") or {}
    if not isinstance(pipeline, dict):
        return False, {}
    status = str(pipeline.get("status") or "").upper()
    markets = {str(value) for value in (pipeline.get("markets") or pipeline.get("markets_scanned") or [])}
    scanned_at = _parse_iso_moment(pipeline.get("scanned_at"))
    generated_at = _parse_iso_moment(snapshot.get("generated_at"))
    official_contract_complete = (
        event_pipeline is not None
        and pipeline.get("contract_version") == "official-event-pipeline-v1"
        and event_pipeline.pipeline_complete(snapshot)
    )
    status_ready = (
        official_contract_complete
        if pipeline.get("contract_version") == "official-event-pipeline-v1"
        else status in {"SCANNED", "READY", "READY_EMPTY", "COMPLETE"}
    )
    complete = (
        status_ready
        and markets == {"a_share", "hk", "us"}
        and scanned_at is not None
        and generated_at is not None
        and scanned_at <= generated_at
    )
    return complete, pipeline


def _candidate_event_scan_complete(pipeline: dict, market_key: str, symbol: str) -> bool:
    """Return whether this exact candidate was included in the official-source scan."""

    scanned = pipeline.get("scanned_symbols") or pipeline.get("symbols_scanned") or {}
    if not isinstance(scanned, dict):
        return False
    symbols = scanned.get(market_key) or []
    return str(symbol).lower() in {str(value).lower() for value in symbols}


def _event_market_scan_complete(snapshot: dict, pipeline: dict, market_key: str) -> bool:
    """Check one market independently while the calibrated track stays global."""

    scanned_at = _parse_iso_moment(pipeline.get("scanned_at"))
    generated_at = _parse_iso_moment(snapshot.get("generated_at"))
    if scanned_at is None or generated_at is None or scanned_at > generated_at:
        return False
    if pipeline.get("contract_version") == "official-event-pipeline-v1":
        return bool(
            event_pipeline is not None
            and event_pipeline.pipeline_market_complete(snapshot, market_key)
        )
    status = str(pipeline.get("status") or "").upper()
    markets = {str(value) for value in (pipeline.get("markets") or pipeline.get("markets_scanned") or [])}
    return status in {"SCANNED", "READY", "READY_EMPTY", "COMPLETE", "PARTIAL"} and market_key in markets


def _finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _candidate_prediction(model: dict, market_key: str, code: str) -> dict | None:
    predictions = model.get("predictions")
    prediction = None
    if isinstance(predictions, list):
        prediction = next(
            (
                item
                for item in predictions
                if isinstance(item, dict)
                and str(item.get("market") or "").lower() == market_key.lower()
                and str(item.get("code") or item.get("symbol") or "").lower() == code.lower()
            ),
            None,
        )
    elif isinstance(predictions, dict):
        prediction = predictions.get(f"{market_key}:{code}") or predictions.get(code)
    if not isinstance(prediction, dict):
        return None
    required_numbers = ("probability", "expected_net_utility", "transaction_cost", "tail_risk")
    if prediction.get("calibrated") is not True or not all(_finite_number(prediction.get(key)) for key in required_numbers):
        return None
    if not 0 <= prediction["probability"] <= 1 or prediction["transaction_cost"] < 0 or prediction["tail_risk"] < 0:
        return None
    model_id = prediction.get("model_id") or model.get("model_id")
    label_version = prediction.get("label_version") or model.get("label_version")
    if not model_id or not label_version:
        return None
    result = dict(prediction)
    result["model_id"] = model_id
    result["label_version"] = label_version
    return result


def _candidate_shadow_prediction(model: dict, market_key: str, code: str) -> dict | None:
    """Return auditable Shadow evidence without creating a formal prediction.

    Shadow probabilities intentionally live under ``shadow_predictions`` and
    are never consumed by :func:`_candidate_prediction`.  This separate parser
    is also a trust boundary: malformed or production-claiming rows disappear
    from research output instead of affecting the strict global gate.
    """

    predictions = model.get("shadow_predictions")
    prediction = None
    if isinstance(predictions, list):
        prediction = next(
            (
                item
                for item in predictions
                if isinstance(item, dict)
                and str(item.get("market") or "").lower() == market_key.lower()
                and str(item.get("code") or item.get("symbol") or "").lower() == code.lower()
            ),
            None,
        )
    elif isinstance(predictions, dict):
        prediction = predictions.get(f"{market_key}:{code}") or predictions.get(code)
    if not isinstance(prediction, dict):
        return None

    required_numbers = (
        "probability",
        "expected_net_return",
        "expected_net_utility",
        "transaction_cost",
        "tail_risk",
    )
    if not all(_finite_number(prediction.get(key)) for key in required_numbers):
        return None
    if (
        not 0 <= prediction["probability"] <= 1
        or prediction["transaction_cost"] < 0
        or prediction["tail_risk"] < 0
    ):
        return None
    if prediction.get("participates_in_decision") is True or prediction.get("production_eligible") is True:
        return None

    market_model = (model.get("market_models") or {}).get(market_key) or {}
    model_id = prediction.get("model_id") or market_model.get("model_id") or model.get("model_id")
    label_version = prediction.get("label_version") or market_model.get("label_version") or model.get("label_version")
    if not model_id or not label_version:
        return None
    result = {
        key: prediction.get(key)
        for key in (
            "probability",
            "expected_net_return",
            "expected_net_utility",
            "transaction_cost",
            "tail_risk",
            "market_validation_status",
            "prediction_as_of",
        )
        if key in prediction
    }
    result["market_validation_status"] = (
        prediction.get("market_validation_status")
        or prediction.get("validation_status")
        or prediction.get("status")
    )
    result.update(
        {
            "status": "SHADOW_ONLY",
            "model_id": model_id,
            "label_version": label_version,
            "feature_schema_version": model.get("feature_schema_version"),
            # Each market is fit independently.  Keep the selected row joined
            # to that market's artifact/cutoff rather than the aggregate
            # three-market envelope, otherwise outcome replay cannot identify
            # the exact model that emitted the probability.
            "artifact_sha256": (
                prediction.get("artifact_sha256")
                or market_model.get("artifact_sha256")
                or model.get("artifact_sha256")
            ),
            "training_cutoff": (
                prediction.get("training_cutoff")
                or market_model.get("training_cutoff")
                or model.get("training_cutoff")
            ),
            "fit_data_cutoff": (
                prediction.get("fit_data_cutoff")
                or market_model.get("fit_data_cutoff")
                or model.get("fit_data_cutoff")
            ),
            "validation_cutoff": market_model.get("validation_cutoff") or model.get("validation_cutoff"),
            "last_training_signal_date": (
                market_model.get("last_training_signal_date") or model.get("last_training_signal_date")
            ),
            "last_calibration_signal_date": (
                market_model.get("last_calibration_signal_date") or model.get("last_calibration_signal_date")
            ),
            "training_provenance": model.get("training_provenance"),
            "calibrated": False,
            "participates_in_decision": False,
            "production_eligible": False,
        }
    )
    return result


def unavailable_ten_day_shadow_contract(reason_code: str, error_type: str | None = None) -> dict:
    """Publish an explicit model card when Shadow construction cannot run."""

    result = {
        "model_id": TEN_DAY_SHADOW_MODEL_ID,
        "label_version": TEN_DAY_LABEL_VERSION,
        "feature_schema_version": TEN_DAY_SHADOW_FEATURE_SCHEMA,
        "status": "UNAVAILABLE",
        "calibrated": False,
        "costs_ready": False,
        "tail_risk_ready": False,
        "participates_in_decision": False,
        "production_eligible": False,
        "probability": None,
        "training_cutoff": None,
        "training_provenance": "current_universe_historical_backfill",
        "market_models": {},
        "validation": {},
        "limitations": [
            "Shadow 模型不参与正式决策；输入、样本或模型完整性异常时严格降级。"
        ],
        "artifact_sha256": None,
        "shadow_predictions": [],
        "reason_codes": [reason_code],
    }
    if error_type:
        result["error_type"] = error_type
    return result


def unavailable_historical_replay_summary(
    reason_code: str,
    error_type: str | None = None,
) -> dict:
    """Return a non-authorizing public card when the replay cannot be read.

    The archived-shortlist replay is retrospective research, not a replacement
    for the prospective point-in-time ledger.  Keep that trust boundary even
    when its artifact or implementation is unavailable.
    """

    result = {
        "schema_version": "archived-shortlist-replay-summary-v1",
        "model_id": "archived-shortlist-replay-v1",
        "track": "ARCHIVED_SHORTLIST_REPLAY",
        "evidence_class": "RETROSPECTIVE",
        "status": "UNAVAILABLE",
        "universe_scope": "ARCHIVED_SHORTLIST_ONLY",
        "full_point_in_time_universe": False,
        "included_in_live_observation_performance": False,
        "included_in_shadow_research": False,
        "included_in_executable_performance": False,
        "calibrated": False,
        "participates_in_decision": False,
        "production_eligible": False,
        "promotion_eligible": False,
        "authorizes_production": False,
        "reason_codes": [reason_code],
    }
    if error_type:
        result["error_type"] = error_type
    return result


def load_historical_replay_summary(
    path: pathlib.Path = HISTORICAL_REPLAY_ARTIFACT_PATH,
) -> dict:
    """Load, validate, and bound the cloud-produced retrospective replay."""

    if historical_replay is None:
        return unavailable_historical_replay_summary(
            "HISTORICAL_REPLAY_MODULE_UNAVAILABLE"
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return unavailable_historical_replay_summary(
            "HISTORICAL_REPLAY_ARTIFACT_MISSING"
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return unavailable_historical_replay_summary(
            "HISTORICAL_REPLAY_ARTIFACT_UNREADABLE",
            type(exc).__name__,
        )
    try:
        validated = historical_replay.validate_replay_artifact(payload)
        summary = historical_replay.public_model_summary(
            payload if validated is None else validated
        )
        if not isinstance(summary, dict):
            raise TypeError("historical replay public summary must be an object")
        summary = dict(summary)
        # Defense in depth: a retrospective artifact can never grant authority,
        # even if a later summary schema accidentally changes its defaults.
        summary.update(
            {
                "track": "ARCHIVED_SHORTLIST_REPLAY",
                "evidence_class": "RETROSPECTIVE",
                "universe_scope": "ARCHIVED_SHORTLIST_ONLY",
                "full_point_in_time_universe": False,
                "included_in_live_observation_performance": False,
                "included_in_shadow_research": False,
                "included_in_executable_performance": False,
                "calibrated": False,
                "participates_in_decision": False,
                "production_eligible": False,
                "promotion_eligible": False,
                "authorizes_production": False,
            }
        )
        json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False)
        return summary
    except Exception as exc:
        return unavailable_historical_replay_summary(
            "HISTORICAL_REPLAY_ARTIFACT_INVALID",
            type(exc).__name__,
        )


def build_ten_day_shadow_model_contract(snapshot: dict, generated_at: dt.datetime | str) -> dict:
    """Build one in-memory Shadow contract from the freshly populated caches.

    The model implementation owns statistical validation.  The selector owns
    the production safety boundary and forcibly strips every field that could
    make a current-universe backfill look executable.
    """

    if ten_day_model is None:
        return unavailable_ten_day_shadow_contract("TEN_DAY_SHADOW_MODEL_MODULE_UNAVAILABLE")
    kline_maps = {
        "a_share": _load_a_share_kline_cache(),
        "hk": _load_hk_us_kline_cache("hk"),
        "us": _load_hk_us_kline_cache("us"),
    }
    try:
        contract = ten_day_model.build_snapshot_model_contract(
            snapshot,
            kline_maps,
            generated_at,
        )
        if not isinstance(contract, dict):
            raise TypeError("ten-day Shadow builder returned a non-object")
        if not contract.get("model_id") or not contract.get("label_version"):
            raise ValueError("ten-day Shadow model identity is incomplete")
        if contract.get("training_provenance") != "current_universe_historical_backfill":
            raise ValueError("ten-day Shadow training provenance is invalid")
        if any(
            contract.get(key) is True
            for key in ("calibrated", "participates_in_decision", "production_eligible")
        ):
            raise ValueError("ten-day Shadow contract attempted to self-authorize")
        predictions = contract.get("shadow_predictions")
        if not isinstance(predictions, list):
            raise ValueError("ten-day Shadow predictions must be a list")
    except Exception as exc:
        return unavailable_ten_day_shadow_contract(
            "TEN_DAY_SHADOW_MODEL_INTEGRITY_ERROR",
            type(exc).__name__,
        )

    result = dict(contract)
    # These assignments are deliberate, even when the model implementation
    # already emits the same values.  A Shadow artifact can never unlock the
    # formal gate through an accidental future schema change.
    result["calibrated"] = False
    result["participates_in_decision"] = False
    result["production_eligible"] = False
    result["probability"] = None
    result.pop("predictions", None)
    return result


def _stable_prediction_id(snapshot: dict, prediction: dict, market_key: str, code: str) -> str:
    scheduled_slot = (snapshot.get("automation") or {}).get("scheduled_slot")
    identity = "|".join(
        str(value or "")
        for value in (
            "global-10d-v1",
            scheduled_slot or snapshot.get("generated_at"),
            snapshot.get("target_date"),
            market_key,
            code,
            prediction.get("model_id"),
            prediction.get("label_version"),
        )
    )
    return f"pred_{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:24]}"


def _research_candidate_snapshot(candidate: dict, market_key: str, shadow_prediction: dict | None) -> dict:
    """Freeze the minimum UI evidence needed to display the selected research row.

    The complete 800-name in-memory pool is intentionally not published.  This
    compact object prevents the UI from silently substituting a Legacy
    watchlist row when the server selected a technical-only candidate.
    """

    fields = (
        "code",
        "symbol",
        "name",
        "role",
        "price",
        "entry_price",
        "signal_price",
        "change_pct",
        "current_change_pct",
        "signal_change_pct",
        "realtime",
        "amount_yi",
        "amount_currency",
        "turnover_pct",
        "vol_ratio",
        "float_mcap_yi",
        "market_liquidity_percentile",
        "market_cap_percentile",
        "reason_tags",
        "theme_tags",
        "candidate_lineage",
        "score",
        "pre_score",
        "screen_score",
        "screen_rank",
        "score_tier",
        "technical_screen_eligible",
        "legacy_complete",
        "deep_scored",
        "legacy_rank",
        "confidence",
        "recommendation_degree",
        "legacy",
        "v2",
        "analysis_projects",
        "data_quality",
        "risk_items",
        "risk_flags",
        "decision_gates",
        "execution_state",
        "estimated_2d_range",
        "estimated_10d_range",
        "estimated_2w_range",
        "stop_loss",
        "take_profit_reference",
        "reasons",
    )
    result = {key: candidate.get(key) for key in fields if key in candidate}
    result.update(
        {
            "candidate_snapshot_version": "research-candidate-v1",
            "market_key": market_key,
            "research_only": True,
            "legacy_complete": (candidate.get("legacy") or {}).get("complete") is not False
            and candidate.get("legacy_complete") is not False
            and candidate.get("score_tier") != "technical_only",
        }
    )
    if shadow_prediction:
        result["shadow_model"] = dict(shadow_prediction)
    return result


def _latest_completed_market_session(
    market_key: str,
    generated_at: dt.datetime | str,
) -> dt.date:
    """Return the latest exchange session whose regular close is observable."""

    if isinstance(generated_at, dt.datetime):
        anchor = generated_at
    else:
        anchor = dt.datetime.fromisoformat(str(generated_at or "").replace("Z", "+00:00"))
    if anchor.tzinfo is None or anchor.utcoffset() is None:
        raise ValueError("generated_at must be timezone-aware")

    quote_session = expected_quote_session(market_key, anchor)
    session_close = dt.datetime.fromisoformat(session_close_at(market_key, quote_session))
    if anchor >= session_close:
        return quote_session

    # During a regular session expected_quote_session points at today's still
    # incomplete bar. Asking immediately before that session's open returns the
    # previous completed exchange session, including across holidays/weekends.
    session_open = dt.datetime.fromisoformat(session_open_at(market_key, quote_session))
    return expected_quote_session(market_key, session_open - dt.timedelta(microseconds=1))


def _shadow_rank_eligible(
    model: dict,
    market_key: str,
    shadow_prediction: dict | None,
    generated_at: dt.datetime | str | None,
) -> bool:
    """Gate Shadow utility separately from evidence visibility."""

    if not isinstance(shadow_prediction, dict):
        return False
    top_status = str(model.get("status") or model.get("calibration_status") or "").upper()
    market_model = (model.get("market_models") or {}).get(market_key) or {}
    market_status = str(market_model.get("status") or "").upper()
    row_status = str(
        shadow_prediction.get("market_validation_status")
        or shadow_prediction.get("validation_status")
        or ""
    ).upper()
    utility = shadow_prediction.get("expected_net_utility")
    try:
        latest_completed = _latest_completed_market_session(market_key, generated_at)
    except (TypeError, ValueError, KeyError):
        return False
    prediction_as_of = str(shadow_prediction.get("prediction_as_of") or "")
    return bool(
        top_status == "SHADOW_READY"
        and market_status == "SHADOW_READY"
        and row_status == "SHADOW_READY"
        and prediction_as_of == latest_completed.isoformat()
        and _finite_number(utility)
        and utility > 0
    )


def build_event_feed(snapshot: dict) -> dict:
    generated_at = snapshot.get("generated_at")
    existing_events = snapshot.get("events") or {}
    existing_pipeline = existing_events.get("pipeline") or snapshot.get("event_pipeline")
    pipeline = dict(existing_pipeline) if isinstance(existing_pipeline, dict) else {
        "status": "PARTIAL",
        "scanned_at": generated_at,
        "markets": [],
        "reason_code": "AUTOMATIC_EVENT_PIPELINE_NOT_CONFIGURED",
    }
    items: list[dict] = []
    seen: set[str] = set()
    for existing in (existing_events.get("items") or []):
        if not isinstance(existing, dict):
            continue
        item = dict(existing)
        event_id = item.get("event_id") or _event_id(
            [item.get("market"), item.get("symbol"), item.get("source"), item.get("title"), item.get("published_at")]
        )
        if event_id in seen:
            continue
        item["event_id"] = event_id
        seen.add(event_id)
        items.append(item)
    for market_key, section in (snapshot.get("markets") or {}).items():
        decision = (section or {}).get("decision") or {}
        rows = _decision_candidates(decision)
        for candidate in rows:
            code = candidate.get("code") or candidate.get("symbol")
            lineage = candidate.get("candidate_lineage") or {}
            for route in lineage.get("recall_routes") or []:
                if route.get("route") != "event":
                    continue
                event_id = _event_id([market_key, code, route.get("source"), route.get("reason"), route.get("published_at")])
                if event_id in seen:
                    continue
                seen.add(event_id)
                items.append(
                    {
                        "event_id": event_id,
                        "event_type": "announcement_or_news",
                        "market": market_key,
                        "symbol": code,
                        "company": candidate.get("name"),
                        "title": route.get("reason") or candidate.get("reason_tags") or "候选池事件",
                        "source": route.get("source"),
                        "published_at": route.get("published_at"),
                        "ingested_at": route.get("observed_at") or generated_at,
                        "direction": "unknown",
                        "impact_score": round(safe_float(((candidate.get("v2") or {}).get("factor_groups") or {}).get("event", {}).get("contribution")), 2),
                        "url": route.get("url"),
                        "evidence_status": route.get("evidence_status") or "partial",
                    }
                )
        decision_candidate = decision.get("primary") or decision.get("blocked_candidate")
        if isinstance(decision_candidate, dict):
            code = decision_candidate.get("code") or decision_candidate.get("symbol")
            event_id = _event_id([market_key, code, snapshot.get("snapshot_key"), "model_signal"])
            if event_id not in seen:
                seen.add(event_id)
                items.append(
                    {
                        "event_id": event_id,
                        "event_type": "model_signal",
                        "market": market_key,
                        "symbol": code,
                        "company": decision_candidate.get("name"),
                        "title": f"{decision_candidate.get('name') or code} 进入本轮{section.get('label') or market_key}决策",
                        "source": "selector_v2_shadow",
                        "published_at": generated_at,
                        "ingested_at": generated_at,
                        "direction": "positive" if decision.get("primary") else "neutral",
                        "impact_score": safe_float((decision_candidate.get("v2") or {}).get("rule_score")),
                        "url": None,
                        "evidence_status": "model",
                    }
                )
    items.sort(key=lambda item: str(item.get("ingested_at") or ""), reverse=True)
    return {
        "generated_at": generated_at,
        "pipeline": pipeline,
        "items": items,
        "stats": {
            "total": len(items),
            "partial_evidence": sum(1 for item in items if item.get("evidence_status") == "partial"),
            "model_signals": sum(1 for item in items if item.get("event_type") == "model_signal"),
            "automatic_external": sum(1 for item in items if _automatic_event_decision_eligible(item, snapshot)),
        },
    }


def _rule_priority_contract(
    candidate: dict,
    *,
    pipeline_scanned: bool,
    positive_event: bool,
    market_state: str,
) -> dict:
    v2 = candidate.get("v2") or {}
    # Use absolute, bounded source scores rather than within-market percentiles.
    # A one-stock curated pool must not receive an artificial 100th-percentile
    # advantage over a broader market candidate pool.
    v2_rule_score = clamp(safe_float(v2.get("rule_score")) / 100, 0.0, 1.0)
    legacy_score = clamp(
        safe_float(candidate.get("recommendation_degree", candidate.get("confidence"))) / 100,
        0.0,
        1.0,
    )
    quality = clamp(safe_float((candidate.get("data_quality") or {}).get("score")) / 100, 0.0, 1.0)
    weighted = {
        "v2_rule_score": round(v2_rule_score * 35.0, 2),
        "legacy_recommendation": round(legacy_score * 35.0, 2),
        "data_quality": round(quality * 20.0, 2),
        "event_pipeline_scan": 5.0 if pipeline_scanned else 0.0,
        "verified_positive_event": 5.0 if positive_event else 0.0,
    }
    gates = [gate for gate in (candidate.get("decision_gates") or []) if isinstance(gate, dict)]
    block_count = sum(1 for gate in gates if str(gate.get("status") or "").upper() == "BLOCK")
    warning_count = sum(1 for gate in gates if str(gate.get("status") or "").upper() == "WARN")
    warning_count += len(candidate.get("risk_items") or []) + len(candidate.get("risk_flags") or [])
    risk_penalty = min(45.0, block_count * 30.0 + warning_count * 1.5)
    market_penalty = 20.0 if market_state == "BLOCKED" else 8.0 if market_state == "DEGRADED" else 0.0
    score = clamp(sum(weighted.values()) - risk_penalty - market_penalty, 0.0, 100.0)
    return {
        "score_kind": "RULE_PRIORITY",
        "rule_priority_score": round(score, 2),
        "components": weighted,
        "risk_penalty": round(risk_penalty, 2),
        "market_state_penalty": round(market_penalty, 2),
        "calibrated": False,
        "probability": None,
    }


def build_global_ten_day_decision(snapshot: dict) -> dict:
    """Create a strict cross-market action without promoting Legacy signals."""

    events = (snapshot.get("events") or {}).get("items") or []
    automatic_external = [item for item in events if _automatic_external_event_verified(item, snapshot)]
    pipeline_scanned, pipeline = _event_pipeline_scan_state(snapshot)
    model = ((snapshot.get("analysis_models") or {}).get("ten_day_return") or {})
    model_status = str(model.get("status") or model.get("calibration_status") or "").upper()
    calibrated = model.get("calibrated") is True and model_status in {"READY", "CALIBRATED", "PRODUCTION"}
    costs_ready = model.get("costs_ready") is True or model.get("transaction_costs_ready") is True
    tail_ready = model.get("tail_risk_ready") is True or model.get("expected_shortfall_ready") is True
    participates = model.get("participates_in_decision") is True
    model_ready = calibrated and costs_ready and tail_ready and participates

    market_states: dict[str, dict] = {}
    evaluated: list[dict] = []
    research_rows: list[dict] = []
    research_candidate_snapshots: dict[tuple[str, str], dict] = {}
    executable: list[dict] = []
    for market_key in ("a_share", "hk", "us"):
        section = ((snapshot.get("markets") or {}).get(market_key) or {}) or {}
        decision = section.get("decision") or {}
        stats = section.get("stats") or {}
        pool = section.get("pool_health") or {}
        quote_health = section.get("quote_health") or {}
        pool_state = str(pool.get("state") or pool.get("status") or pool.get("data_state") or "").upper()
        pool_codes = list(pool.get("reason_codes") or [])
        decision_codes = list(decision.get("blocker_codes") or [])
        pool_degraded = pool_state == "DEGRADED" or bool(pool_codes) or any(
            any(token in str(code) for token in ("POOL_COVERAGE", "BROAD_POOL", "QUOTE_COVERAGE"))
            for code in decision_codes
        )
        origin = str(stats.get("universe_origin") or "")
        regime_payload = section.get("market_regime") or {}
        regime = regime_payload if isinstance(regime_payload, str) else regime_payload.get("state")
        reasons: list[str] = []
        if pool_degraded:
            reasons.append("POOL_COVERAGE_INCOMPLETE")
        expected_origin = "dynamic_snapshot" if market_key == "a_share" else DYNAMIC_MARKET_ORIGIN
        if origin in {"curated_static", "curated_fallback"}:
            reasons.append("CURATED_STATIC_UNIVERSE")
        elif origin == DYNAMIC_MARKET_CACHE_ORIGIN:
            reasons.append("DYNAMIC_DISCOVERY_CACHE_USED")
        elif origin != expected_origin:
            reasons.append("DYNAMIC_RECALL_CONTRACT_INCOMPLETE")
        if not regime or regime == "unknown":
            reasons.append("MARKET_CONTEXT_MISSING")
        quote_coverage = quote_health.get("quote_coverage")
        realtime_coverage = quote_health.get("realtime_coverage", quote_coverage)
        quote_ready = (
            str(quote_health.get("status") or "").lower() == "available"
            and _finite_number(quote_coverage)
            and quote_coverage >= 0.98
            and _finite_number(realtime_coverage)
            and realtime_coverage >= 0.98
            and int(quote_health.get("requested_count") or 0) > 0
        )
        if not quote_ready:
            reasons.append("QUOTE_HEALTH_INCOMPLETE")
        state_name = "BLOCKED" if pool_degraded else "DEGRADED" if reasons else "READY"
        market_states[market_key] = {
            "state": state_name,
            "universe_origin": origin or None,
            "reason_codes": list(dict.fromkeys(reasons)),
            "quote_health": {
                "status": quote_health.get("status") or "missing",
                "requested_count": quote_health.get("requested_count"),
                "quote_count": quote_health.get("quote_count"),
                "quote_coverage": quote_coverage,
                "realtime_count": quote_health.get("realtime_count"),
                "realtime_coverage": realtime_coverage,
            },
        }
        market_pipeline_scanned = _event_market_scan_complete(snapshot, pipeline, market_key)

        candidates = _section_candidate_pool(section)
        for candidate in candidates:
            code = str(candidate.get("code") or candidate.get("symbol") or "")
            if not code:
                continue
            gates = candidate.get("decision_gates") or []
            hard_blocked = candidate.get("execution_state") == "BLOCKED" or any(
                gate.get("status") == "BLOCK" for gate in gates if isinstance(gate, dict)
            )
            gates_ready = bool(gates) and all(
                isinstance(gate, dict) and gate.get("status") == "PASS" for gate in gates
            )
            quality = candidate.get("data_quality") or {}
            required_inputs = [
                item for item in (quality.get("inputs") or []) if isinstance(item, dict) and item.get("required")
            ]
            quality_ready = bool(required_inputs) and all(item.get("state") == "fresh" for item in required_inputs)
            positive_events = [
                item
                for item in automatic_external
                if _automatic_event_decision_eligible(item, snapshot, market_key=market_key, symbol=code)
            ]
            positive_event = bool(positive_events)
            # A bounded market scan may fail for one symbol while preserving
            # independently auditable successes for others. Keep market-level
            # completeness strict below; do not mislabel these successes as
            # source failures in the per-candidate evidence summary.
            scan_coverage = (
                event_pipeline.candidate_scan_coverage(snapshot, market_key, code)
                if event_pipeline is not None
                and pipeline.get("coverage_version") == event_pipeline.EVENT_COVERAGE_VERSION
                else None
            )
            candidate_event_scanned = (
                scan_coverage.get("verified") is True
                if scan_coverage is not None
                else bool(market_pipeline_scanned and _candidate_event_scan_complete(pipeline, market_key, code))
            )
            material_negative = any(
                _material_negative_event(item, snapshot, market_key=market_key, symbol=code) for item in events
            )
            structural_risk_blockers: list[str] = []
            if hard_blocked:
                structural_risk_blockers.append("CANDIDATE_EXECUTION_BLOCKED")
            if not gates_ready:
                structural_risk_blockers.append("DECISION_GATES_NOT_ALL_PASS")
            if not quality_ready:
                structural_risk_blockers.append("REQUIRED_INPUTS_INCOMPLETE")
            if candidate.get("legacy_complete") is False or candidate.get("score_tier") == "technical_only":
                structural_risk_blockers.append("LEGACY_DEEP_SCORE_MISSING")
            if material_negative:
                structural_risk_blockers.append("MATERIAL_NEGATIVE_EVENT")
            structural_risk_status = (
                "BLOCKED"
                if hard_blocked or material_negative
                else "INCOMPLETE"
                if structural_risk_blockers
                else "PASS"
            )
            positive_enrichment_status = (
                ("SCANNED_WITH_POSITIVE" if positive_events else "SCANNED_NO_POSITIVE")
                if candidate_event_scanned
                else "NOT_SELECTED"
                if (scan_coverage is not None and scan_coverage.get("status") == "NOT_SCANNED"
                    and pipeline.get("status") in {"READY", "READY_EMPTY", "PARTIAL"})
                or (scan_coverage is None and market_pipeline_scanned)
                else "SOURCE_UNAVAILABLE"
            )
            prediction = _candidate_prediction(model, market_key, code) if model_ready else None
            shadow_prediction = _candidate_shadow_prediction(model, market_key, code)
            if prediction:
                prediction["prediction_id"] = prediction.get("prediction_id") or _stable_prediction_id(
                    snapshot, prediction, market_key, code
                )
            if shadow_prediction:
                # The technical model owns a separate identity from the
                # rule-based research_priority ledger row.
                shadow_prediction["prediction_id"] = _stable_prediction_id(
                    snapshot,
                    shadow_prediction,
                    market_key,
                    code,
                )
                shadow_prediction["rank_eligible"] = _shadow_rank_eligible(
                    model,
                    market_key,
                    shadow_prediction,
                    snapshot.get("generated_at"),
                )
            candidate_blockers = list(reasons)
            if hard_blocked:
                candidate_blockers.append("CANDIDATE_EXECUTION_BLOCKED")
            if not gates_ready:
                candidate_blockers.append("DECISION_GATES_NOT_ALL_PASS")
            if not quality_ready:
                candidate_blockers.append("REQUIRED_INPUTS_INCOMPLETE")
            if candidate.get("legacy_complete") is False or candidate.get("score_tier") == "technical_only":
                candidate_blockers.append("LEGACY_DEEP_SCORE_MISSING")
            if not market_pipeline_scanned:
                candidate_blockers.append("EVENT_PIPELINE_NOT_SCANNED")
            elif not candidate_event_scanned:
                candidate_blockers.append("EVENT_CANDIDATE_NOT_SCANNED")
            if not positive_event:
                candidate_blockers.append("VERIFIED_POSITIVE_EVENT_MISSING")
            if material_negative:
                candidate_blockers.append("MATERIAL_NEGATIVE_EVENT")
            if not model_ready:
                candidate_blockers.append("TEN_DAY_MODEL_NOT_READY")
            if not prediction:
                candidate_blockers.append("TEN_DAY_PREDICTION_MISSING")
            elif prediction["expected_net_utility"] <= 0:
                candidate_blockers.append("NON_POSITIVE_EXPECTED_NET_UTILITY")
            priority = _rule_priority_contract(
                candidate,
                pipeline_scanned=market_pipeline_scanned,
                positive_event=positive_event,
                market_state=state_name,
            )
            window = section.get("trade_window") or (market_trade_windows(
                snapshot.get("generated_at") or snapshot.get("target_date"),
                horizon_sessions=FORECAST_TRADE_DAYS,
            )[market_key])
            shadow_identity = {
                "model_id": SHADOW_TEN_DAY_MODEL_ID,
                "label_version": SHADOW_TEN_DAY_LABEL_VERSION,
            }
            shadow_prediction_id = _stable_prediction_id(snapshot, shadow_identity, market_key, code)
            row = {
                "market": market_key,
                "code": code,
                "name": candidate.get("name"),
                "status": "EXECUTABLE" if not candidate_blockers else "RESEARCH_ONLY",
                "score_kind": "TEN_DAY_EXPECTED_NET_UTILITY" if prediction else "RULE_PRIORITY",
                "legacy_signal": decision.get("action"),
                "legacy_recommendation_degree": candidate.get("recommendation_degree", candidate.get("confidence")),
                "v2_rank": (candidate.get("v2") or {}).get("rank"),
                "v2_rank_universe_size": (candidate.get("v2") or {}).get("rank_universe_size"),
                "priority_score": priority["rule_priority_score"],
                "rule_priority_score": priority["rule_priority_score"],
                "priority_components": priority["components"],
                "priority_risk_penalty": priority["risk_penalty"],
                "priority_market_penalty": priority["market_state_penalty"],
                "probability": prediction.get("probability") if prediction else None,
                "expected_net_utility": prediction.get("expected_net_utility") if prediction else None,
                "transaction_cost": prediction.get("transaction_cost") if prediction else None,
                "tail_risk": prediction.get("tail_risk") if prediction else None,
                "model_id": prediction.get("model_id") if prediction else SHADOW_TEN_DAY_MODEL_ID,
                "label_version": prediction.get("label_version") if prediction else SHADOW_TEN_DAY_LABEL_VERSION,
                "prediction_id": prediction.get("prediction_id") if prediction else shadow_prediction_id,
                "calibrated": bool(prediction and prediction.get("calibrated") is True),
                "calendar_id": window.get("calendar_id") or calendar_id(market_key),
                "calendar_version": window.get("calendar_version") or CALENDAR_VERSION,
                "entry_trade_date": window.get("entry_trade_date"),
                "forecast_end_trade_date": window.get("forecast_end_trade_date"),
                "entry_price": candidate.get("entry_price") or candidate.get("price"),
                "estimated_2d_range": candidate.get("estimated_2d_range"),
                "estimated_10d_range": candidate.get("estimated_10d_range") or candidate.get("estimated_2w_range"),
                "shadow_model": shadow_prediction,
                "event_candidate_scanned": candidate_event_scanned,
                "verified_positive_event_ids": [item.get("event_id") for item in positive_events if item.get("event_id")],
                "risk_screen": {
                    "contract_version": "candidate-structural-risk-v1",
                    "scope": "full_candidate_pool",
                    "status": structural_risk_status,
                    "official_filing_checked": candidate_event_scanned,
                    "blocker_codes": list(dict.fromkeys(structural_risk_blockers)),
                },
                "positive_event_enrichment": {
                    "contract_version": "official-positive-event-enrichment-v1",
                    "scope": "bounded_priority_sample",
                    "status": positive_enrichment_status,
                    "event_ids": [item.get("event_id") for item in positive_events if item.get("event_id")],
                },
                "blocker_codes": list(dict.fromkeys(candidate_blockers)),
            }
            evaluated.append(row)
            research_candidate_snapshots[(market_key, code)] = _research_candidate_snapshot(
                candidate,
                market_key,
                shadow_prediction,
            )
            if state_name != "BLOCKED" and not hard_blocked and not material_negative:
                research_rows.append(row)
            if not candidate_blockers:
                executable.append(row)

    def research_sort_key(item: dict) -> tuple:
        shadow = item.get("shadow_model")
        shadow_eligible = bool(isinstance(shadow, dict) and shadow.get("rank_eligible") is True)
        shadow_utility = (
            shadow.get("expected_net_utility")
            if shadow_eligible and _finite_number(shadow.get("expected_net_utility"))
            else None
        )
        return (
            shadow_eligible,
            float(shadow_utility) if shadow_utility is not None else safe_float(item.get("rule_priority_score")),
            safe_float((shadow or {}).get("probability")) if shadow_eligible else 0.0,
            safe_float(item.get("rule_priority_score")),
            item.get("market", ""),
            item.get("code", ""),
        )

    research_rows.sort(key=research_sort_key, reverse=True)
    research_priority = dict(research_rows[0]) if research_rows else None
    if research_priority:
        selected_candidate_snapshot = research_candidate_snapshots.get(
            (research_priority["market"], research_priority["code"])
        )
        research_priority["candidate_snapshot"] = selected_candidate_snapshot
        # ``research_priority`` is itself a published live candidate consumed
        # by the Worker and deployment verifier.  Keep the compact nested
        # snapshot for the full UI evidence, but also repeat the canonical
        # quote envelope at the row boundary so it cannot be mistaken for an
        # unverified price when the winner came from the technical-only pool.
        if isinstance(selected_candidate_snapshot, dict):
            realtime = selected_candidate_snapshot.get("realtime")
            if isinstance(realtime, dict):
                research_priority["realtime"] = dict(realtime)
        research_priority.update(
            {
                "status": "RESEARCH_ONLY",
                "score_kind": "RULE_PRIORITY",
                "research_sort_basis": (
                    "SHADOW_EXPECTED_NET_UTILITY"
                    if (research_priority.get("shadow_model") or {}).get("rank_eligible") is True
                    else "RULE_PRIORITY"
                ),
                "priority_score_kind": "auditable_rule_priority_v1",
                "model_id": SHADOW_TEN_DAY_MODEL_ID,
                "label_version": SHADOW_TEN_DAY_LABEL_VERSION,
                "probability": None,
                "expected_net_utility": None,
                "transaction_cost": None,
                "tail_risk": None,
                "calibrated": False,
                "prediction_id": _stable_prediction_id(
                    snapshot,
                    {"model_id": SHADOW_TEN_DAY_MODEL_ID, "label_version": SHADOW_TEN_DAY_LABEL_VERSION},
                    research_priority["market"],
                    research_priority["code"],
                ),
            }
        )
    blocker_codes: list[str] = []
    if any(item.get("state") != "READY" for item in market_states.values()):
        blocker_codes.append("MARKET_COVERAGE_INCOMPLETE")
    if not pipeline_scanned:
        blocker_codes.append("EVENT_PIPELINE_NOT_SCANNED")
    if not any(item.get("verified_positive_event_ids") for item in evaluated):
        blocker_codes.append("VERIFIED_POSITIVE_EVENT_MISSING")
    if not calibrated:
        blocker_codes.append("TEN_DAY_PROBABILITY_UNCALIBRATED")
    if not costs_ready:
        blocker_codes.append("TRANSACTION_COST_MODEL_MISSING")
    if not tail_ready:
        blocker_codes.append("TAIL_RISK_MODEL_MISSING")
    if not participates:
        blocker_codes.append("TEN_DAY_MODEL_NOT_AUTHORIZED")
    if not executable:
        blocker_codes.append("NO_CANDIDATE_PASSED_STRICT_GATE")
    executable.sort(key=lambda item: item["expected_net_utility"], reverse=True)
    action = "REVIEW_EXECUTABLE_PICK" if executable and not blocker_codes else "NO_VALID_PICK"
    selected = executable[0] if action == "REVIEW_EXECUTABLE_PICK" else None
    risk_status_counts = {
        status: sum(
            ((row.get("risk_screen") or {}).get("status") == status)
            for row in evaluated
        )
        for status in ("PASS", "BLOCKED", "INCOMPLETE")
    }
    enrichment_status_counts = {
        status: sum(
            ((row.get("positive_event_enrichment") or {}).get("status") == status)
            for row in evaluated
        )
        for status in (
            "SCANNED_WITH_POSITIVE",
            "SCANNED_NO_POSITIVE",
            "NOT_SELECTED",
            "SOURCE_UNAVAILABLE",
        )
    }
    risk_by_market = {}
    enrichment_by_market = {}
    for market_key in ("a_share", "hk", "us"):
        market_rows = [row for row in evaluated if row.get("market") == market_key]
        market_risk = {
            status: sum(
                ((row.get("risk_screen") or {}).get("status") == status)
                for row in market_rows
            )
            for status in ("PASS", "BLOCKED", "INCOMPLETE")
        }
        market_enrichment = {
            status: sum(
                ((row.get("positive_event_enrichment") or {}).get("status") == status)
                for row in market_rows
            )
            for status in (
                "SCANNED_WITH_POSITIVE",
                "SCANNED_NO_POSITIVE",
                "NOT_SELECTED",
                "SOURCE_UNAVAILABLE",
            )
        }
        risk_by_market[market_key] = {
            "evaluated_candidate_count": len(market_rows),
            "pass_count": market_risk["PASS"],
            "blocked_count": market_risk["BLOCKED"],
            "incomplete_count": market_risk["INCOMPLETE"],
        }
        enrichment_by_market[market_key] = {
            "scanned_candidate_count": (
                market_enrichment["SCANNED_WITH_POSITIVE"]
                + market_enrichment["SCANNED_NO_POSITIVE"]
            ),
            "with_positive_count": market_enrichment["SCANNED_WITH_POSITIVE"],
            "scanned_no_positive_count": market_enrichment["SCANNED_NO_POSITIVE"],
            "not_selected_count": market_enrichment["NOT_SELECTED"],
            "source_unavailable_count": market_enrichment["SOURCE_UNAVAILABLE"],
        }
    return {
        "contract_version": "global-10d-v1",
        "decision_scope": "global_10d",
        "horizon_trade_days": FORECAST_TRADE_DAYS,
        "action": action,
        "action_basis": "strict_cross_market_gate_v1",
        "probability_status": "CALIBRATED" if calibrated else "UNAVAILABLE",
        "probability": selected.get("probability") if selected else None,
        "calibrated": calibrated,
        "primary": selected,
        "research_priority": research_priority,
        "blocker_codes": list(dict.fromkeys(blocker_codes)),
        "market_states": market_states,
        "evaluated_candidates": evaluated,
        "event_pipeline_status": str(pipeline.get("status") or "UNKNOWN").upper(),
        "event_pipeline_scanned": pipeline_scanned,
        "automatic_external_evidence_count": len(automatic_external),
        "event_coverage": {
            "contract_version": "two-tier-event-coverage-v1",
            "risk_screen": {
                "scope": "full_candidate_pool",
                "evaluated_candidate_count": len(evaluated),
                "pass_count": risk_status_counts["PASS"],
                "blocked_count": risk_status_counts["BLOCKED"],
                "incomplete_count": risk_status_counts["INCOMPLETE"],
                "by_market": risk_by_market,
            },
            "positive_event_enrichment": {
                "scope": "bounded_priority_sample",
                "scanned_candidate_count": (
                    enrichment_status_counts["SCANNED_WITH_POSITIVE"]
                    + enrichment_status_counts["SCANNED_NO_POSITIVE"]
                ),
                "with_positive_count": enrichment_status_counts["SCANNED_WITH_POSITIVE"],
                "scanned_no_positive_count": enrichment_status_counts["SCANNED_NO_POSITIVE"],
                "not_selected_count": enrichment_status_counts["NOT_SELECTED"],
                "source_unavailable_count": enrichment_status_counts["SOURCE_UNAVAILABLE"],
                "by_market": enrichment_by_market,
            },
        },
    }


def enrich_snapshot_v2(snapshot: dict) -> dict:
    source_universe_version = snapshot.get("universe_version")
    published_markets = snapshot.get("markets") or {}
    has_dynamic_hk_us = all(
        str((((published_markets.get(market_key) or {}).get("stats") or {}).get("universe_origin") or ""))
        in {DYNAMIC_MARKET_ORIGIN, DYNAMIC_MARKET_CACHE_ORIGIN}
        for market_key in ("hk", "us")
    )
    effective_universe_version = (
        str(source_universe_version)
        if source_universe_version
        else UNIVERSE_VERSION
        if has_dynamic_hk_us
        else "recall-v2-4-a300-full-score"
    )
    snapshot["schema_version"] = SCHEMA_VERSION
    snapshot["selector_mode"] = SELECTOR_MODE
    snapshot["weights_version"] = V2_WEIGHTS_VERSION
    snapshot["universe_version"] = effective_universe_version
    snapshot.setdefault("automation", automation_metadata())
    target_date = str(snapshot.get("target_date") or snapshot.get("generated_at") or now_cn().date().isoformat())[:10]
    snapshot["target_date"] = target_date
    window_anchor = snapshot.get("generated_at") or target_date
    trade_windows = market_trade_windows(window_anchor, horizon_sessions=FORECAST_TRADE_DAYS)
    snapshot["calendar_version"] = CALENDAR_VERSION
    snapshot["next_trade_dates"] = {
        market_key: window["entry_trade_date"] for market_key, window in trade_windows.items()
    }
    snapshot["forecast_end_dates"] = {
        market_key: window["forecast_end_trade_date"] for market_key, window in trade_windows.items()
    }
    snapshot["next_trade_date"] = min(snapshot["next_trade_dates"].values())
    snapshot["forecast_end_date"] = max(snapshot["forecast_end_dates"].values())
    (snapshot.setdefault("analysis_models", {})).setdefault(
        "dual_low",
        {
            "model_id": DUAL_LOW_MODEL_ID,
            "package_version": DUAL_LOW_PACKAGE_VERSION,
            "strategy_id": DUAL_LOW_STRATEGY_ID,
            "mode": "shadow_overlay",
            "status": "unavailable",
            "reason_code": "SNAPSHOT_MODEL_NOT_RUN",
            "supported_markets": ["a_share"],
            "pool_scope": DUAL_LOW_POOL_SCOPE,
            "participates_in_decision": False,
        },
    )
    snapshot["analysis_models"].setdefault(
        "ten_day_return",
        {
            "model_id": "ten-day-net-return-v0",
            "label_version": TEN_DAY_LABEL_VERSION,
            "status": "planned",
            "calibrated": False,
            "costs_ready": False,
            "tail_risk_ready": False,
            "participates_in_decision": False,
            "probability": None,
        },
    )
    snapshot["analysis_models"]["ten_day_return"].setdefault("label_version", TEN_DAY_LABEL_VERSION)
    global_market = snapshot.get("market") or {}
    markets = snapshot.get("markets") or {}
    for market_key, section in markets.items():
        section["trade_window"] = dict(trade_windows[market_key])
        decision = (section or {}).get("decision") or {}
        market_context = global_market if market_key == "a_share" else (section.get("market_context") or {})
        candidates = _section_candidate_pool(section)
        enrich_market_candidates(candidates, market_key, market_context)
        section["market_regime"] = classify_market_regime(market_key, market_context, candidates)
        stats = section.setdefault("stats", {})
        if "universe_origin" not in stats:
            stats["universe_origin"] = (
                DYNAMIC_MARKET_ORIGIN
                if market_key in ("hk", "us") and source_universe_version == UNIVERSE_VERSION
                else "curated_static"
                if market_key in ("hk", "us")
                else "dynamic_snapshot"
            )
    if not markets and isinstance(snapshot.get("decision"), dict):
        candidates = _decision_candidates(snapshot["decision"])
        enrich_market_candidates(candidates, "a_share", global_market)
    snapshot["events"] = build_event_feed(snapshot)
    snapshot["global_decision"] = build_global_ten_day_decision(snapshot)
    snapshot["production_rule_inputs"] = production_rule_model.build_production_rule_inputs(snapshot)
    snapshot["production_decision"] = production_rule_model.build_production_decision(snapshot)
    # Compute only at generation, while the complete point-in-time scoring pool
    # is still present. Never reconstruct a new ranking from an archived shortlist.
    if any("_candidate_pool" in section for section in markets.values() if isinstance(section, dict)):
        snapshot["return_opportunities"] = return_opportunity.build_return_opportunities(
            snapshot,
            {market: _section_candidate_pool(section) for market, section in markets.items()},
            metadata_by_market=snapshot.get("opportunity_metadata") or opportunity_reference_metadata(),
        )
    for section in markets.values():
        if isinstance(section, dict):
            section.pop("_candidate_pool", None)
    qualification_usable = snapshot["production_decision"]["action"] == "QUALIFIED_PICK"
    calibrated_decision_usable = snapshot["global_decision"]["action"] == "REVIEW_EXECUTABLE_PICK"
    snapshot["data_health"] = {
        "decision_usable": qualification_usable or calibrated_decision_usable,
        "decision_mode": (
            "CALIBRATED_MODEL"
            if calibrated_decision_usable
            else "QUALIFIED_RULE"
            if qualification_usable
            else "ABSTAIN"
        ),
        "qualification_usable": qualification_usable,
        "calibrated_decision_usable": calibrated_decision_usable,
        "market_states": snapshot["global_decision"]["market_states"],
        "automatic_external_evidence_count": snapshot["global_decision"]["automatic_external_evidence_count"],
        "probability_status": snapshot["global_decision"]["probability_status"],
        "blocker_codes": (
            snapshot["production_decision"]["blocker_codes"]
            if not qualification_usable
            else []
        ),
        "calibrated_blocker_codes": snapshot["global_decision"]["blocker_codes"],
    }
    return snapshot


def market_prefix(code: str) -> str:
    if code.startswith(("6", "9")):
        return "sh"
    if code.startswith(("8", "4")):
        return "bj"
    return "sz"


def eastmoney_secid(code: str) -> str:
    return ("1." if code.startswith(("6", "9")) else "0.") + code


def _retry_delay(attempt_index: int) -> float:
    return min(
        NETWORK_RETRY_MAX_DELAY_SECONDS,
        NETWORK_RETRY_BASE_DELAY_SECONDS * (2 ** attempt_index),
    )


def requests_get_with_retry(url: str, **kwargs):
    """Perform a GET with three bounded attempts, including transient HTTP errors."""
    last_error: Exception | None = None
    for attempt in range(NETWORK_RETRY_ATTEMPTS):
        try:
            response = requests.get(url, **kwargs)
            response.raise_for_status()
            return response
        except (requests.RequestException, OSError) as exc:
            last_error = exc
            if attempt + 1 < NETWORK_RETRY_ATTEMPTS:
                time.sleep(_retry_delay(attempt))
    if last_error is not None:
        raise last_error
    raise RuntimeError("request failed without an error")


def market_data_get_with_retry(url: str, **kwargs):
    """Fetch public ranking data without inheriting a broken desktop proxy.

    GitHub-hosted runners normally have no proxy.  Local macOS environments
    often do; using a short-lived direct session keeps scheduled and local
    generation behavior aligned while retaining the same bounded retries.
    """

    attempts = max(1, min(NETWORK_RETRY_ATTEMPTS, int(kwargs.pop("retry_attempts", NETWORK_RETRY_ATTEMPTS))))
    last_error: Exception | None = None
    for attempt in range(attempts):
        session = requests.Session()
        session.trust_env = False
        try:
            response = session.get(url, **kwargs)
            response.raise_for_status()
            return response
        except (requests.RequestException, OSError) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(_retry_delay(attempt))
        finally:
            session.close()
    if last_error is not None:
        raise last_error
    raise RuntimeError("market data request failed without an error")


def urlopen_with_retry(request, *, timeout: int):
    """Open Tencent endpoints with the same bounded retry policy."""
    last_error: Exception | None = None
    for attempt in range(NETWORK_RETRY_ATTEMPTS):
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt + 1 < NETWORK_RETRY_ATTEMPTS:
                time.sleep(_retry_delay(attempt))
    if last_error is not None:
        raise last_error
    raise RuntimeError("urlopen failed without an error")


def http_get_json(url: str, params: dict | None = None, timeout: int = 14) -> dict:
    response = requests_get_with_retry(
        url,
        params=params,
        headers={"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"},
        timeout=timeout,
    )
    return response.json()


def serenity_source_status() -> dict:
    status = {
        "repo": "yan-labs/serenity-aleabitoreddit",
        "checked_at": now_cn().isoformat(timespec="seconds"),
        "latest_commit": None,
        "latest_commit_date": None,
        "tweet_archive_span": None,
        "note": "每日生成快照时查询 Serenity repo；若源仓库更新，需复核因子映射后再改变权重。",
    }
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/yan-labs/serenity-aleabitoreddit/commits/main",
            headers={"User-Agent": UA, "Accept": "application/vnd.github+json"},
        )
        commit = json.loads(urllib.request.urlopen(req, timeout=12).read().decode("utf-8"))
        status["latest_commit"] = (commit.get("sha") or "")[:12]
        status["latest_commit_date"] = (((commit.get("commit") or {}).get("committer") or {}).get("date"))
    except Exception as exc:
        status["note"] = f"Serenity repo 查询失败，沿用内置因子；错误: {exc}"
    try:
        req = urllib.request.Request(
            "https://raw.githubusercontent.com/yan-labs/serenity-aleabitoreddit/main/README.md",
            headers={"User-Agent": UA},
        )
        readme = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "ignore")
        match = re.search(r"spanning\s+\*\*([^*]+)\*\*", readme)
        if match:
            status["tweet_archive_span"] = match.group(1).strip()
    except Exception:
        pass
    return status


def load_ths_hot(date_text: str) -> list[dict]:
    url = (
        "http://zx.10jqka.com.cn/event/api/getharden/"
        f"date/{date_text}/orderby/date/orderway/desc/charset/GBK/"
    )
    response = requests_get_with_retry(url, headers={"User-Agent": UA}, timeout=12)
    data = response.json()
    if data.get("errocode", 0) != 0:
        return []
    observed_at = now_cn().isoformat(timespec="seconds")
    rows = []
    for item in data.get("data") or []:
        row = dict(item)
        row.setdefault("source", "ths")
        row.setdefault("recall_route", "event")
        row.setdefault("observed_at", observed_at)
        row.setdefault("published_at", None)
        row.setdefault("url", None)
        rows.append(row)
    return rows


def find_hot_pool(signal_day: dt.date) -> tuple[str, list[dict]]:
    day = signal_day
    for _ in range(8):
        if is_trade_weekday(day):
            date_text = day.isoformat()
            try:
                rows = load_ths_hot(date_text)
                if rows:
                    return date_text, rows
            except Exception:
                pass
        day = previous_weekday(day)
    return signal_day.isoformat(), []


A_SHARE_SINA_BOARD_NODES = {
    "sh_main": "sh_a",
    "sz_main": "sz_a",
    "chinext": "cyb",
    "star": "kcb",
}

A_SHARE_EASTMONEY_BOARD_FILTERS = {
    "sh_main": "m:1+t:2",
    "sz_main": "m:0+t:6",
    "chinext": "m:0+t:80",
    "star": "m:1+t:23",
}

A_SHARE_SINA_RECALL_QUERIES = {
    "liquidity": ("amount", 0),
    "momentum": ("changepercent", 0),
    "activity": ("turnoverratio", 0),
    "pullback": ("changepercent", 1),
}


def _broad_recall_reason(route: str, board: str) -> str:
    board_labels = {
        "sh_main": "沪市主板",
        "sz_main": "深市主板",
        "chinext": "创业板",
        "star": "科创板",
    }
    route_labels = {
        "liquidity": "高流动性",
        "momentum": "相对动量",
        "activity": "交易活跃度",
        "pullback": "可控回调",
    }
    return f"{board_labels.get(board, board)}·{route_labels.get(route, route)}召回"


def _admit_broad_a_share(
    *,
    code: str,
    name: str,
    price: float,
    change_pct: float,
    amount_yi: float,
    turnover_pct: float,
    route: str,
    relaxed: bool,
) -> bool:
    board = a_share_board(code)
    normalized_name = str(name or "").strip()
    if (
        not board
        or "ST" in normalized_name.upper()
        or "退" in normalized_name
        or normalized_name.upper().startswith(("N", "C"))
        or price <= 0
    ):
        return False
    min_amount = 1.5 if relaxed else 3.0
    max_change = 14.0 if board in {"chinext", "star"} else 8.8
    if amount_yi < min_amount or change_pct < -4.5 or change_pct >= max_change:
        return False
    if turnover_pct < 0.5 or turnover_pct > 22:
        return False
    if route == "momentum" and change_pct < 0.8:
        return False
    if route == "pullback" and change_pct >= 0.8:
        return False
    if route == "activity" and turnover_pct < 3.0:
        return False
    return True


def _sina_broad_slice(board: str, route: str, page: int, relaxed: bool) -> list[dict]:
    sort_field, ascending = A_SHARE_SINA_RECALL_QUERIES[route]
    response = requests_get_with_retry(
        "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
        params={
            "num": "100",
            "sort": sort_field,
            "asc": str(ascending),
            "node": A_SHARE_SINA_BOARD_NODES[board],
            "page": str(page),
        },
        headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/stock/"},
        timeout=12,
    )
    payload = response.json()
    if not isinstance(payload, list):
        return []
    observed_at = now_cn().isoformat(timespec="seconds")
    rows: list[dict] = []
    for item in payload:
        code = str(item.get("code") or "")
        if a_share_board(code) != board:
            continue
        name = str(item.get("name") or code)
        price = safe_float(item.get("trade"))
        change_pct = safe_float(item.get("changepercent"))
        amount_yi = safe_float(item.get("amount")) / 100000000
        turnover_pct = safe_float(item.get("turnoverratio"))
        if not _admit_broad_a_share(
            code=code,
            name=name,
            price=price,
            change_pct=change_pct,
            amount_yi=amount_yi,
            turnover_pct=turnover_pct,
            route=route,
            relaxed=relaxed,
        ):
            continue
        route_names = list(dict.fromkeys(["liquidity", route, *(broad_recall_routes({
            "broad_change_pct": change_pct,
            "broad_turnover_pct": turnover_pct,
        }))]))
        rows.append(
            {
                "code": code,
                "name": name,
                "reason": _broad_recall_reason(route, board),
                "source": "sina_broad",
                "recall_routes": route_names,
                "observed_at": observed_at,
                "a_share_board": board,
                "recall_metrics": {
                    "amount_yi": round(amount_yi, 2),
                    "change_pct": change_pct,
                    "turnover_pct": turnover_pct,
                    "pb": nullable_float(item.get("pb")),
                    "pe": nullable_float(item.get("per")),
                },
                "broad_amount_yi": round(amount_yi, 2),
                "broad_change_pct": change_pct,
                "broad_turnover_pct": turnover_pct,
                "pb": nullable_float(item.get("pb")),
                "pe": nullable_float(item.get("per")),
            }
        )
    return rows


def load_sina_broad_market_pool(limit: int = A_SHARE_RECALL_TARGET, relaxed: bool = False) -> list[dict]:
    jobs = [
        (board, route, page)
        for board in A_SHARE_SINA_BOARD_NODES
        for route in A_SHARE_SINA_RECALL_QUERIES
        for page in (1, 2)
    ]
    rows: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = {
            executor.submit(_sina_broad_slice, board, route, page, relaxed): (board, route, page)
            for board, route, page in jobs
        }
        for future in concurrent.futures.as_completed(futures):
            try:
                rows.extend(future.result())
            except Exception:
                continue
    selected, _ = select_diversified_a_share_pool(rows, target=limit)
    return selected


def load_eastmoney_broad_market_pool(
    limit: int = A_SHARE_RECALL_TARGET,
    relaxed: bool = False,
    boards: list[str] | None = None,
) -> list[dict]:
    rows: list[dict] = []
    page_size = 100
    pages = max(1, min(5, math.ceil(max(limit, 300) / page_size)))
    fields = "f2,f3,f6,f8,f9,f10,f12,f14,f20,f21,f23"
    requested_boards = [board for board in (boards or A_SHARE_EASTMONEY_BOARD_FILTERS) if board in A_SHARE_EASTMONEY_BOARD_FILTERS]
    for requested_board in requested_boards:
        for page in range(1, pages + 1):
            try:
                data = http_get_json(
                    "https://push2.eastmoney.com/api/qt/clist/get",
                    {
                        "pn": str(page),
                        "pz": str(page_size),
                        "po": "1",
                        "np": "1",
                        "fltt": "2",
                        "invt": "2",
                        "fid": "f6",
                        "fs": A_SHARE_EASTMONEY_BOARD_FILTERS[requested_board],
                        "fields": fields,
                    },
                    timeout=12,
                )
            except Exception:
                continue
            for item in (data.get("data") or {}).get("diff", []) or []:
                code = str(item.get("f12") or "")
                if a_share_board(code) != requested_board:
                    continue
                name = str(item.get("f14") or "")
                change_pct = safe_float(item.get("f3"))
                amount_yi = safe_float(item.get("f6")) / 100000000
                turnover_pct = safe_float(item.get("f8"))
                price = safe_float(item.get("f2"))
                if not _admit_broad_a_share(
                    code=code,
                    name=name,
                    price=price,
                    change_pct=change_pct,
                    amount_yi=amount_yi,
                    turnover_pct=turnover_pct,
                    route="liquidity",
                    relaxed=relaxed,
                ):
                    continue
                board = a_share_board(code)
                rows.append(
                    {
                        "code": code,
                        "name": name,
                        "reason": _broad_recall_reason("liquidity", str(board or "")),
                        "source": "eastmoney_broad",
                        "recall_routes": broad_recall_routes(
                            {"broad_change_pct": change_pct, "broad_turnover_pct": turnover_pct}
                        ),
                        "observed_at": now_cn().isoformat(timespec="seconds"),
                        "a_share_board": board,
                        "recall_metrics": {
                            "amount_yi": round(amount_yi, 2),
                            "change_pct": change_pct,
                            "turnover_pct": turnover_pct,
                            "pb": nullable_float(item.get("f23")),
                            "pe": nullable_float(item.get("f9")),
                        },
                        "broad_amount_yi": round(amount_yi, 2),
                        "broad_change_pct": change_pct,
                        "broad_turnover_pct": turnover_pct,
                        "pb": nullable_float(item.get("f23")),
                        "pe": nullable_float(item.get("f9")),
                    }
                )
    selected, _ = select_diversified_a_share_pool(rows, target=limit)
    return selected


def load_broad_market_pool(limit: int = A_SHARE_RECALL_TARGET, relaxed: bool = False) -> list[dict]:
    """Load a board-diversified A-share pool, using Sina with Eastmoney recovery."""
    sina_rows = load_sina_broad_market_pool(limit=limit, relaxed=relaxed)
    _, sina_coverage = select_diversified_a_share_pool(sina_rows, target=limit)
    if len(sina_rows) >= limit and not sina_coverage.get("board_shortfalls"):
        return sina_rows[:limit]
    eastmoney_rows = load_eastmoney_broad_market_pool(
        limit=limit,
        relaxed=relaxed,
        boards=list(sina_coverage.get("board_shortfalls") or A_SHARE_EASTMONEY_BOARD_FILTERS),
    )
    combined = merge_candidate_pools([], [*sina_rows, *eastmoney_rows])
    selected, _ = select_diversified_a_share_pool(combined, target=limit)
    return selected


def merge_candidate_pools(event_rows: list[dict], broad_rows: list[dict]) -> list[dict]:
    merged: dict[str, dict] = {}
    for row in broad_rows + event_rows:
        code = row.get("code")
        if not code:
            continue
        if code not in merged:
            merged[code] = dict(row)
            ensure_candidate_lineage(merged[code], "a_share")
            continue
        existing_routes = ((merged[code].get("candidate_lineage") or {}).get("recall_routes") or [])
        incoming_routes = _recall_routes_from_row(row, "a_share")
        previous_reason = merged[code].get("reason") or ""
        current_reason = row.get("reason") or ""
        if current_reason and current_reason not in previous_reason:
            merged[code]["reason"] = "、".join([part for part in [previous_reason, current_reason] if part])
        merged[code].update({key: value for key, value in row.items() if value not in ("", None)})
        merged[code]["candidate_lineage"] = {
            **(merged[code].get("candidate_lineage") or {}),
            "recall_routes": _dedupe_recall_routes([*existing_routes, *incoming_routes]),
        }
        ensure_candidate_lineage(merged[code], "a_share")
    return list(merged.values())


def _candidate_recall_priority(candidate: dict) -> tuple[float, float, float, str]:
    lineage = ensure_candidate_lineage(candidate, "a_share")
    routes = {str(item.get("route") or "") for item in lineage.get("recall_routes") or []}
    route_weights = {
        "event": 32.0,
        "momentum": 16.0,
        "liquidity": 14.0,
        "activity": 10.0,
        "pullback": 8.0,
        "history": 5.0,
    }
    route_score = max((route_weights.get(route, 0.0) for route in routes), default=0.0)
    route_score += min(6.0, max(0, len(routes) - 1) * 2.0)
    amount_yi = max(
        safe_float(candidate.get("broad_amount_yi")),
        safe_float((candidate.get("recall_metrics") or {}).get("amount_yi")),
    )
    change_pct = safe_float(
        candidate.get("broad_change_pct", (candidate.get("recall_metrics") or {}).get("change_pct"))
    )
    turnover_pct = safe_float(
        candidate.get("broad_turnover_pct", (candidate.get("recall_metrics") or {}).get("turnover_pct"))
    )
    liquidity_score = min(22.0, math.log10(max(amount_yi, 0.1) + 1.0) * 10.0)
    tradability_score = max(0.0, 7.0 - abs(change_pct - 1.8) * 0.7)
    activity_score = min(6.0, max(0.0, turnover_pct) * 0.35)
    score = route_score + liquidity_score + tradability_score + activity_score
    candidate["recall_priority_score"] = round(score, 2)
    candidate["a_share_board"] = a_share_board(str(candidate.get("code") or ""))
    lineage["market_segment"] = candidate["a_share_board"]
    return (score, amount_yi, -abs(change_pct - 1.8), str(candidate.get("code") or ""))


def _a_share_route_coverage(candidates: list[dict]) -> dict[str, int]:
    coverage: dict[str, int] = {}
    for candidate in candidates:
        lineage = ensure_candidate_lineage(candidate, "a_share")
        route_names = {
            str(item.get("route") or "legacy")
            for item in lineage.get("recall_routes") or []
        }
        for route in route_names:
            coverage[route] = coverage.get(route, 0) + 1
    return dict(sorted(coverage.items()))


def recall_source_counts(candidates: list[dict], market_key: str) -> dict[str, int]:
    """Count distinct candidates touched by each recall source."""
    counts: dict[str, int] = {}
    for candidate in candidates:
        lineage = ensure_candidate_lineage(candidate, market_key)
        sources = {
            str(route.get("source") or "").strip()
            for route in lineage.get("recall_routes") or []
            if str(route.get("source") or "").strip()
        }
        fallback = str(candidate.get("source") or "").strip()
        if not sources and fallback:
            sources.add(fallback)
        for source in sources:
            counts[source] = counts.get(source, 0) + 1
    return dict(sorted(counts.items()))


def _selection_route_for_candidate(candidate: dict) -> str:
    routes = {
        str(item.get("route") or "")
        for item in ensure_candidate_lineage(candidate, "a_share").get("recall_routes") or []
    }
    for route in ("event", "momentum", "pullback", "liquidity", "history"):
        if route in routes:
            return route
    return "liquidity"


def _candidate_matches_selection_route(candidate: dict, route: str) -> bool:
    routes = {
        str(item.get("route") or "")
        for item in ensure_candidate_lineage(candidate, "a_share").get("recall_routes") or []
    }
    if route == "history":
        live_routes = {"event", "momentum", "pullback", "liquidity", "activity"}
        return "history" in routes and not bool(routes & live_routes)
    return route in routes


def select_diversified_a_share_pool(
    rows: list[dict],
    target: int = A_SHARE_RECALL_TARGET,
    board_targets: dict[str, int] | None = None,
    board_route_targets: dict[str, dict[str, int]] | None = None,
) -> tuple[list[dict], dict]:
    """Select a deterministic, board-diversified A-share recall pool."""
    target = max(0, int(target))
    configured_targets = dict(board_targets or A_SHARE_BOARD_TARGETS)
    configured_route_matrix = {
        board: dict(routes)
        for board, routes in (board_route_targets or A_SHARE_BOARD_ROUTE_TARGETS).items()
        if board in configured_targets
    }
    merged = merge_candidate_pools([], rows)
    admitted = [row for row in merged if a_share_board(str(row.get("code") or ""))]
    ranked = sorted(admitted, key=_candidate_recall_priority, reverse=True)
    by_board = {
        board: [row for row in ranked if row.get("a_share_board") == board]
        for board in configured_targets
    }
    selected: list[dict] = []
    selected_codes: set[str] = set()
    backfill_count = 0
    allocation_order = ("event", "momentum", "pullback", "liquidity", "history")
    for board, board_quota in configured_targets.items():
        board_selected = 0
        route_targets = configured_route_matrix.get(board, {})
        for route in allocation_order:
            quota = max(0, int(route_targets.get(route, 0)))
            matches = [
                row
                for row in by_board.get(board, [])
                if str(row.get("code") or "") not in selected_codes
                and _candidate_matches_selection_route(row, route)
            ]
            for row in matches[:quota]:
                code = str(row.get("code") or "")
                row["selection_route"] = route
                selected.append(row)
                selected_codes.add(code)
                board_selected += 1
        board_deficit = max(0, int(board_quota) - board_selected)
        for row in by_board.get(board, []):
            if board_deficit <= 0:
                break
            code = str(row.get("code") or "")
            if code and code not in selected_codes:
                row["selection_route"] = _selection_route_for_candidate(row)
                selected.append(row)
                selected_codes.add(code)
                board_deficit -= 1
                backfill_count += 1
    if len(selected) < target:
        for row in ranked:
            code = str(row.get("code") or "")
            if not code or code in selected_codes:
                continue
            row["selection_route"] = _selection_route_for_candidate(row)
            selected.append(row)
            selected_codes.add(code)
            backfill_count += 1
            if len(selected) >= target:
                break
    selected = selected[:target]
    board_coverage = {
        board: sum(1 for row in selected if row.get("a_share_board") == board)
        for board in configured_targets
    }
    board_shortfalls = {
        board: max(0, int(configured_targets[board]) - board_coverage.get(board, 0))
        for board in configured_targets
        if board_coverage.get(board, 0) < int(configured_targets[board])
    }
    selection_route_counts: dict[str, int] = {}
    for row in selected:
        route = str(row.get("selection_route") or _selection_route_for_candidate(row))
        selection_route_counts[route] = selection_route_counts.get(route, 0) + 1
    route_targets = {
        route: sum(int(routes.get(route, 0)) for routes in configured_route_matrix.values())
        for route in A_SHARE_ROUTE_TARGETS
    }
    complete_route_counts = {
        route: selection_route_counts.get(route, 0)
        for route in A_SHARE_ROUTE_TARGETS
    }
    route_shortfalls = {
        route: max(0, expected - selection_route_counts.get(route, 0))
        for route, expected in route_targets.items()
        if selection_route_counts.get(route, 0) < expected
    }
    coverage = {
        "target_count": target,
        "selected_count": len(selected),
        "shortfall_count": max(0, target - len(selected)),
        "board_targets": configured_targets,
        "board_coverage": board_coverage,
        "board_shortfalls": board_shortfalls,
        "route_targets": route_targets,
        "route_counts": complete_route_counts,
        "route_shortfalls": route_shortfalls,
        "route_hit_counts": _a_share_route_coverage(selected),
        "route_coverage": _a_share_route_coverage(selected),
        "backfill_count": backfill_count,
    }
    return selected, coverage


def cached_a_share_pool(
    limit: int = 40,
    max_age_trade_weekdays: int = 5,
    as_of: dt.date | None = None,
) -> list[dict]:
    merged: dict[str, dict] = {}
    as_of = as_of or now_cn().date()
    paths = sorted(PICKS.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    for path in paths[:220]:
        parsed = parse_cache_name(path)
        if not parsed or not is_history_candidate_fresh(parsed[1], as_of, max_age_trade_weekdays):
            continue
        history_age = trade_weekday_age(parsed[1], as_of)
        try:
            pick = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        section = ((pick.get("markets") or {}).get("a_share") or {})
        decision = section.get("decision") or pick.get("decision") or {}
        rows = [decision.get("primary"), decision.get("blocked_candidate"), *((decision.get("watchlist") or []))]
        for row in rows:
            if not row:
                continue
            code = str(row.get("code") or "")
            if not code or code.startswith(("8", "4", "9")):
                continue
            merged.setdefault(
                code,
                {
                    "code": code,
                    "reason": row.get("reason_tags") or "历史候选池复扫",
                    "source": "cached_history_pool",
                    "recall_route": "history",
                    "observed_at": pick.get("generated_at"),
                    "history_signal_date": parsed[1],
                    "history_age_trade_weekdays": history_age,
                    "history_decay_weight": round(0.75 ** safe_float(history_age), 4),
                },
            )
            if len(merged) >= limit:
                return list(merged.values())
    return list(merged.values())


def tencent_quote(codes: list[str]) -> dict[str, dict]:
    result: dict[str, dict] = {}
    last_error: Exception | None = None
    session = market_session("a_share")
    for start in range(0, len(codes), 70):
        batch = codes[start : start + 70]
        prefixed = [market_prefix(code) + code for code in batch]
        url = "https://qt.gtimg.cn/q=" + ",".join(prefixed)
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            raw = urlopen_with_retry(req, timeout=16).read().decode("gbk", "ignore")
        except Exception as exc:
            # Preserve successful batches.  A 300-name pool spans five
            # requests, so one transient batch must not erase the other four.
            last_error = exc
            continue
        for line in raw.strip().split(";"):
            if not line.strip() or "=\"" not in line:
                continue
            key = line.split("=")[0].split("_")[-1]
            vals = line.split('"')[1].split("~")
            if len(vals) < 53:
                continue
            code = key[2:]
            fetched_at = now_cn().isoformat(timespec="seconds")
            source_as_of = parse_cn_quote_timestamp(vals[30])
            result[code] = {
                "code": code,
                "name": vals[1],
                "price": safe_float(vals[3]),
                "current_price": safe_float(vals[3]),
                "entry_price": safe_float(vals[3]),
                "last_close": safe_float(vals[4]),
                "open": safe_float(vals[5]),
                "change_pct": safe_float(vals[32]),
                "current_change_pct": safe_float(vals[32]),
                "high": safe_float(vals[33]),
                "low": safe_float(vals[34]),
                "volume": safe_float(vals[36]),
                "volume_unit": "lot",
                "amount_wan": safe_float(vals[37]),
                "amount_wan_raw": nullable_float(vals[37]),
                "turnover_pct": safe_float(vals[38]),
                "pe_ttm": safe_float(vals[39]),
                "amplitude_pct": safe_float(vals[43]),
                "mcap_yi": safe_float(vals[44]),
                "float_mcap_yi": safe_float(vals[45]),
                "pb": safe_float(vals[46]),
                "limit_up": safe_float(vals[47]),
                "limit_down": safe_float(vals[48]),
                "vol_ratio": safe_float(vals[49]),
                "pe_static": safe_float(vals[52]),
                "fundamentals": {
                    "pe_ttm": nullable_float(vals[39]),
                    "pb": nullable_float(vals[46]),
                    "total_mcap_yi": nullable_float(vals[44]),
                    "currency": "CNY",
                    "source": "Tencent realtime quote",
                    "source_as_of": source_as_of,
                },
                "realtime": {
                    "price": safe_float(vals[3]),
                    "change_pct": safe_float(vals[32]),
                    "session": session["session"],
                    "session_label": session["label"],
                    "source": "Tencent realtime quote",
                    "source_as_of": source_as_of,
                    "fetched_at": fetched_at,
                    "updated_at": source_as_of or fetched_at,
                    "volume_unit": "lot",
                },
            }
        time.sleep(0.12)
    if not result and last_error is not None:
        raise last_error
    return result


def index_quotes() -> dict:
    mapping = {
        "sh000001": "上证指数",
        "sz399001": "深证成指",
        "sz399006": "创业板指",
        "sh000300": "沪深300",
    }
    url = "https://qt.gtimg.cn/q=" + ",".join(mapping)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        raw = urlopen_with_retry(req, timeout=12).read().decode("gbk", "ignore")
    except Exception:
        return {"items": [], "risk": "unknown", "risk_note": "指数接口暂不可用"}

    items = []
    for line in raw.strip().split(";"):
        if not line.strip() or "=\"" not in line:
            continue
        key = line.split("=")[0].split("_")[-1]
        vals = line.split('"')[1].split("~")
        if len(vals) < 33:
            continue
        items.append({"code": key, "name": vals[1], "change_pct": safe_float(vals[32])})
    negatives = sum(1 for item in items if item["change_pct"] < -0.7)
    gem = next((item for item in items if item["code"] == "sz399006"), None)
    if negatives >= 3 or (gem and gem["change_pct"] < -1.2):
        risk = "high"
        note = "主要指数偏弱，早盘不宜硬追强势股。"
    elif negatives >= 2:
        risk = "medium"
        note = "指数分歧，降低仓位或等待确认。"
    else:
        risk = "normal"
        note = "指数环境未触发系统性风险拦截。"
    return {"items": items, "risk": risk, "risk_note": note}


def market_context_from_benchmark(market_key: str) -> dict:
    """Build an honest HK/US regime input from the benchmark daily series."""

    benchmark_map = {
        "hk": ("^HSI", "恒生指数"),
        "us": ("^GSPC", "标普500"),
    }
    if market_key not in benchmark_map:
        raise ValueError(f"unsupported benchmark market: {market_key}")
    symbol, name = benchmark_map[market_key]
    kline = yahoo_chart_kline(symbol, 90)
    if len(kline) < 2:
        return {
            "benchmark": symbol,
            "benchmarks": [],
            "items": [],
            "risk": "unknown",
            "risk_note": f"{name}日线暂不可用，不对市场环境做乐观推断。",
            "state": "unknown",
            "data_state": "DEGRADED",
            "source": "Yahoo Finance daily chart",
            "source_as_of": None,
        }

    last = kline[-1]
    previous = kline[-2]
    close = safe_float(last.get("close"))
    previous_close = safe_float(previous.get("close"))
    day_change = safe_float(last.get("change_pct"))
    if not day_change and previous_close > 0:
        day_change = pct_change(close, previous_close)
    five_day_change = (
        pct_change(close, safe_float(kline[-6].get("close")))
        if len(kline) >= 6 and safe_float(kline[-6].get("close")) > 0
        else None
    )

    if day_change <= -1.8 or (five_day_change is not None and five_day_change <= -4.5):
        risk, state = "high", "risk_off"
        note = f"{name}短期走弱，降低追涨和仓位容忍度。"
    elif abs(day_change) >= 2.5 or (five_day_change is not None and abs(five_day_change) >= 7.0):
        risk, state = "medium", "high_vol"
        note = f"{name}波动偏高，放大滑点和回撤假设。"
    elif day_change >= 0.5 or (five_day_change is not None and five_day_change >= 2.0):
        risk, state = "normal", "trend_risk_on"
        note = f"{name}运行偏强，未触发系统性风险拦截。"
    else:
        risk, state = "normal", "range"
        note = f"{name}维持震荡，不额外放大风险偏好。"

    item = {
        "code": symbol,
        "name": name,
        "close": round(close, 4),
        "change_pct": round(day_change, 2),
        "change_5d_pct": round(five_day_change, 2) if five_day_change is not None else None,
        "source_as_of": last.get("date"),
    }
    return {
        "benchmark": symbol,
        "benchmarks": [item],
        "items": [item],
        "risk": risk,
        "risk_note": note,
        "state": state,
        "data_state": "READY",
        "source": "Yahoo Finance daily chart",
        "source_as_of": last.get("date"),
    }


def daily_dragon_tiger(date_text: str) -> dict[str, dict]:
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    params = {
        "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
        "columns": "ALL",
        "filter": f"(TRADE_DATE>='{date_text}')(TRADE_DATE<='{date_text}')",
        "pageNumber": "1",
        "pageSize": "500",
        "sortColumns": "BILLBOARD_NET_AMT",
        "sortTypes": "-1",
        "source": "WEB",
        "client": "WEB",
    }
    try:
        data = http_get_json(url, params=params, timeout=18)
        rows = ((data.get("result") or {}).get("data")) or []
    except Exception:
        rows = []
    by_code: dict[str, dict] = {}
    for row in rows:
        code = row.get("SECURITY_CODE") or ""
        if not code:
            continue
        item = by_code.setdefault(
            code,
            {
                "net_buy_wan": 0.0,
                "buy_wan": 0.0,
                "sell_wan": 0.0,
                "reason": row.get("EXPLANATION", ""),
                "records": 0,
            },
        )
        item["records"] += 1
        item["net_buy_wan"] += safe_float(row.get("BILLBOARD_NET_AMT")) / 10000
        item["buy_wan"] += safe_float(row.get("BILLBOARD_BUY_AMT")) / 10000
        item["sell_wan"] += safe_float(row.get("BILLBOARD_SELL_AMT")) / 10000
    return by_code


def industry_heat() -> dict:
    url = "https://push2.eastmoney.com/api/qt/clist/get"
    params = {
        "pn": "1",
        "pz": "100",
        "po": "1",
        "np": "1",
        "fltt": "2",
        "invt": "2",
        "fs": "m:90+t:2",
        "fields": "f2,f3,f4,f12,f13,f14,f104,f105,f128,f136,f140,f141,f207",
    }
    try:
        data = http_get_json(url, params=params, timeout=14)
        rows = (data.get("data") or {}).get("diff") or []
    except Exception:
        rows = []
    top = []
    for idx, item in enumerate(rows[:12], 1):
        top.append(
            {
                "rank": idx,
                "name": item.get("f14", ""),
                "change_pct": safe_float(item.get("f3")),
                "leader": item.get("f140", ""),
                "leader_change": safe_float(item.get("f136")),
                "up_count": item.get("f104", 0),
                "down_count": item.get("f105", 0),
            }
        )
    return {"top": top, "total": len(rows)}


def baidu_stock_kline(code: str, limit: int = MODEL_KLINE_HISTORY_LIMIT) -> list[dict]:
    url = "https://finance.pae.baidu.com/selfselect/getstockquotation"
    params = {
        "all": "1",
        "isIndex": "false",
        "isBk": "false",
        "isBlock": "false",
        "isFutures": "false",
        "isStock": "true",
        "newFormat": "1",
        "group": "quotation_kline_ab",
        "finClientType": "pc",
        "code": code,
        "ktype": "1",
    }
    headers = {
        "User-Agent": UA,
        "Accept": "application/vnd.finance-web.v1+json",
        "Origin": "https://gushitong.baidu.com",
        "Referer": "https://gushitong.baidu.com/",
    }
    try:
        response = requests_get_with_retry(url, params=params, headers=headers, timeout=12)
        data = response.json()
        market = (((data.get("Result") or {}).get("newMarketData") or {}).get("marketData")) or ""
    except Exception:
        return []
    rows = []
    for line in market.split(";")[-limit:]:
        parts = line.split(",")
        if len(parts) < 18:
            continue
        rows.append(
            {
                "date": parts[1],
                "open": safe_float(parts[2]),
                "close": safe_float(parts[3]),
                "volume": safe_float(parts[4]),
                "high": safe_float(parts[5]),
                "low": safe_float(parts[6]),
                "amount": safe_float(parts[7]),
                "amplitude": 0.0,
                "change_pct": safe_float(str(parts[9]).replace("%", "")),
                "turnover": safe_float(parts[10]),
                "ma5": safe_float(parts[12]),
                "ma10": safe_float(parts[14]),
                "ma20": safe_float(parts[16]),
            }
        )
    return rows


def eastmoney_stock_kline(code: str, limit: int = MODEL_KLINE_HISTORY_LIMIT) -> list[dict]:
    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    params = {
        "secid": eastmoney_secid(code),
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": "101",
        "fqt": "1",
        "end": "20500101",
        "lmt": str(limit),
    }
    try:
        data = http_get_json(url, params=params, timeout=5)
        klines = ((data.get("data") or {}).get("klines")) or []
    except Exception:
        return []
    rows = []
    for line in klines:
        parts = line.split(",")
        if len(parts) < 11:
            continue
        rows.append(
            {
                "date": parts[0],
                "open": safe_float(parts[1]),
                "close": safe_float(parts[2]),
                "high": safe_float(parts[3]),
                "low": safe_float(parts[4]),
                "volume": safe_float(parts[5]),
                "amount": safe_float(parts[6]),
                "amplitude": safe_float(parts[7]),
                "change_pct": safe_float(parts[8]),
                "turnover": safe_float(parts[10]),
                "price_adjustment": "eastmoney_fqt_1_qfq",
                "volume_unit": "lot",
            }
        )
    return rows


def tencent_stock_kline(
    code: str,
    limit: int = MODEL_KLINE_HISTORY_LIMIT,
    *,
    require_qfq: bool = False,
) -> list[dict]:
    symbol = market_prefix(code) + code
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    params = {"param": f"{symbol},day,,,{limit},qfq"}
    try:
        response = requests_get_with_retry(
            url,
            params=params,
            headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"},
            timeout=10,
        )
        data = response.json()
        payload = ((data.get("data") or {}).get(symbol) or {})
        qfq_klines = payload.get("qfqday") or []
        # ``day`` has no verifiable adjustment basis. Legacy charts may retain
        # it as a last-resort fallback, but model/cache history must fail closed
        # unless Tencent explicitly returns its qfq series.
        klines = qfq_klines if require_qfq else qfq_klines or payload.get("day") or []
    except Exception:
        return []
    rows = []
    for idx, parts in enumerate(klines[-limit:]):
        if len(parts) < 6:
            continue
        close = safe_float(parts[2])
        prev_close = rows[-1]["close"] if rows else close
        high = safe_float(parts[3])
        low = safe_float(parts[4])
        rows.append(
            {
                "date": parts[0],
                "open": safe_float(parts[1]),
                "close": close,
                "high": high,
                "low": low,
                "volume": safe_float(parts[5]),
                "amount": 0,
                "amplitude": pct_change(high, low) if low else 0,
                "change_pct": pct_change(close, prev_close),
                "turnover": 0,
                "price_adjustment": "tencent_qfqday" if qfq_klines else "tencent_adjustment_unknown",
                "volume_unit": "lot",
            }
        )
    return rows


def stock_kline(code: str, limit: int = MODEL_KLINE_HISTORY_LIMIT) -> list[dict]:
    """Legacy chart chain; Baidu remains available outside model training."""

    rows = baidu_stock_kline(code, limit)
    if rows:
        return rows
    rows = eastmoney_stock_kline(code, limit)
    if rows:
        return rows
    return tencent_stock_kline(code, limit)


def yahoo_a_share_symbol(code: str) -> str:
    """Map the production Shanghai/Shenzhen boards to Yahoo symbols."""

    return f"{code}.SS" if str(code).startswith(("5", "6", "9")) else f"{code}.SZ"


def qfq_stock_kline(code: str, limit: int = MODEL_KLINE_HISTORY_LIMIT) -> list[dict]:
    """Return only a series with an explicit corporate-action adjustment.

    Eastmoney ``fqt=1`` and Tencent ``qfqday`` are explicit qfq contracts.
    Baidu is intentionally absent because its response does not expose a
    verifiable adjustment basis suitable for total-return model training.
    Yahoo is the final independent fallback and is accepted only through
    :func:`yahoo_chart_kline`, which requires ``adjclose`` and adjusts the full
    OHLC row with the same factor.
    """

    rows = eastmoney_stock_kline(code, limit)
    if rows:
        return rows
    rows = tencent_stock_kline(code, limit, require_qfq=True)
    if rows:
        return rows
    return yahoo_chart_kline(yahoo_a_share_symbol(code), limit)


def _load_a_share_kline_cache() -> dict[str, list[dict]]:
    try:
        payload = json.loads(A_SHARE_KLINE_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if (
        not isinstance(payload, dict)
        or payload.get("version") != A_SHARE_KLINE_CACHE_VERSION
        or payload.get("adjustment_policy") != A_SHARE_KLINE_ADJUSTMENT_POLICY
    ):
        return {}
    rows_by_code = payload.get("rows")
    if not isinstance(rows_by_code, dict):
        return {}
    result: dict[str, list[dict]] = {}
    for code, rows in rows_by_code.items():
        if isinstance(code, str) and isinstance(rows, list) and rows:
            result[code] = rows[-MODEL_KLINE_HISTORY_LIMIT:]
    return result


def _save_a_share_kline_cache(rows_by_code: dict[str, list[dict]]) -> None:
    if not rows_by_code:
        return
    payload = {
        "version": A_SHARE_KLINE_CACHE_VERSION,
        "adjustment_policy": A_SHARE_KLINE_ADJUSTMENT_POLICY,
        "updated_at": now_cn().isoformat(timespec="seconds"),
        "rows": {
            code: rows[-MODEL_KLINE_HISTORY_LIMIT:]
            for code, rows in sorted(rows_by_code.items())
            if rows
        },
    }
    try:
        A_SHARE_KLINE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        temp_path = A_SHARE_KLINE_CACHE.with_suffix(".tmp")
        temp_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        temp_path.replace(A_SHARE_KLINE_CACHE)
    except OSError:
        # The cache is an optimization only. A read-only or full filesystem
        # must not prevent an otherwise valid snapshot from being generated.
        return


def _kline_cache_age_days(rows: list[dict], expected_session: dt.date) -> int | None:
    if not rows:
        return None
    try:
        last_session = dt.date.fromisoformat(str(rows[-1].get("date") or "")[:10])
    except ValueError:
        return None
    return (expected_session - last_session).days


def _kline_cache_is_previous_session(rows: list[dict], expected_session: dt.date) -> bool:
    if not rows:
        return False
    try:
        last_session = dt.date.fromisoformat(str(rows[-1].get("date") or "")[:10])
        missing_sessions = session_dates(
            "a_share",
            last_session + dt.timedelta(days=1),
            expected_session,
        )
    except Exception:
        return False
    return len(missing_sessions) == 1 and missing_sessions[0] == expected_session


def _kline_rows_are_current(rows: list[dict], expected_session: dt.date) -> bool:
    """Accept only the expected A-share session or its immediate predecessor.

    Daily providers can lag the current trading session while it is still open,
    so one exchange session of lag is valid and is completed by the realtime
    quote overlay. Older or future data must not count toward K-line coverage.
    """

    age_days = _kline_cache_age_days(rows, expected_session)
    return age_days == 0 or _kline_cache_is_previous_session(rows, expected_session)


def a_share_kline_map(
    codes: list[str],
    limit: int = MODEL_KLINE_HISTORY_LIMIT,
) -> dict[str, list[dict]]:
    unique = list(dict.fromkeys(str(code or "") for code in codes if code))
    if not unique:
        return {}
    try:
        expected_session = expected_quote_session("a_share", now_cn())
    except Exception:
        expected_session = now_cn().date()
    cached = _load_a_share_kline_cache()
    result: dict[str, list[dict]] = {}
    fallback: dict[str, list[dict]] = {}
    refresh_codes: list[str] = []
    minimum_history = min(max(1, int(limit)), MODEL_KLINE_MIN_HISTORY)
    for code in unique:
        rows = cached.get(code) or []
        age_days = _kline_cache_age_days(rows, expected_session)
        if age_days == 0 and len(rows) >= minimum_history:
            result[code] = rows[-limit:]
        else:
            refresh_codes.append(code)
            if len(rows) >= 31 and (
                age_days == 0 or _kline_cache_is_previous_session(rows, expected_session)
            ):
                fallback[code] = rows[-limit:]

    def fetch_batch(batch: list[str], workers: int) -> dict[str, list[dict]]:
        fetched: dict[str, list[dict]] = {}
        if not batch:
            return fetched
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(batch))) as executor:
            futures = {executor.submit(qfq_stock_kline, code, limit): code for code in batch}
            for future in concurrent.futures.as_completed(futures):
                code = futures[future]
                try:
                    rows = future.result()
                except Exception:
                    rows = []
                if rows and _kline_rows_are_current(rows, expected_session):
                    fetched[code] = rows[-limit:]
        return fetched

    result.update(fetch_batch(refresh_codes, 12))
    # Public providers occasionally omit a random subset under concurrency.
    # Retry only missing codes at low concurrency; never repeat all 300.
    for _ in range(2):
        missing = [code for code in refresh_codes if code not in result]
        if not missing:
            break
        result.update(fetch_batch(missing, 4))
    for code, rows in fallback.items():
        result.setdefault(code, rows)
    _save_a_share_kline_cache({code: result[code] for code in unique if code in result})
    return result


def overlay_a_share_quote_bar(kline: list[dict], quote: dict, limit: int = 70) -> list[dict]:
    """Append/replace today's partial daily bar with the realtime quote.

    Cached history therefore remains useful across the seven daily checkpoints
    without freezing the technical score at the first request of the day.
    """

    rows = [dict(row) for row in (kline or []) if isinstance(row, dict)]
    source_as_of = str(((quote.get("realtime") or {}).get("source_as_of") or ""))
    bar_date = source_as_of[:10]
    try:
        dt.date.fromisoformat(bar_date)
    except ValueError:
        return rows[-limit:]
    close = safe_float(quote.get("price"))
    if close <= 0:
        return rows[-limit:]
    open_ = safe_float(quote.get("open")) or close
    high = max(safe_float(quote.get("high")), open_, close)
    low_value = safe_float(quote.get("low"))
    low = min(value for value in (low_value, open_, close) if value > 0)
    bar = {
        "date": bar_date,
        "open": open_,
        "close": close,
        "high": high,
        "low": low,
        "volume": safe_float(quote.get("volume")),
        "volume_unit": quote.get("volume_unit") or (quote.get("realtime") or {}).get("volume_unit") or "lot",
        "amount": safe_float(quote.get("amount_wan")) * 10000,
        "amplitude": safe_float(quote.get("amplitude_pct")),
        "change_pct": safe_float(quote.get("change_pct")),
        "turnover": safe_float(quote.get("turnover_pct")),
    }
    if rows and str(rows[-1].get("date") or "")[:10] == bar_date:
        rows[-1] = bar
    elif not rows or str(rows[-1].get("date") or "")[:10] < bar_date:
        rows.append(bar)
    return rows[-limit:]


def cached_market_kline(market_key: str, symbol: str) -> list[dict]:
    symbol = str(symbol or "").upper()
    if not symbol:
        return []
    paths = sorted(PICKS.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    for path in paths[:180]:
        try:
            pick = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        section = ((pick.get("markets") or {}).get(market_key) or {})
        decision = section.get("decision") or {}
        rows = [decision.get("primary"), decision.get("blocked_candidate"), *((decision.get("watchlist") or []))]
        for row in rows:
            if not row:
                continue
            code = str(row.get("code") or row.get("symbol") or "").upper()
            if code == symbol and row.get("kline"):
                return row["kline"]
    return []


def _load_hk_us_kline_cache(market_key: str) -> dict[str, list[dict]]:
    try:
        payload = json.loads(HK_US_KLINE_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(payload, dict) or payload.get("version") != HK_US_KLINE_CACHE_VERSION:
        return {}
    section = ((payload.get("markets") or {}).get(market_key) or {})
    rows_by_symbol = section.get("rows") if isinstance(section, dict) else None
    if not isinstance(rows_by_symbol, dict):
        return {}
    return {
        str(symbol): rows[-MODEL_KLINE_HISTORY_LIMIT:]
        for symbol, rows in rows_by_symbol.items()
        if isinstance(symbol, str) and isinstance(rows, list) and rows
    }


def _save_hk_us_kline_cache(market_key: str, rows_by_symbol: dict[str, list[dict]]) -> None:
    if not rows_by_symbol:
        return
    try:
        payload = json.loads(HK_US_KLINE_CACHE.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("version") != HK_US_KLINE_CACHE_VERSION:
            payload = {"version": HK_US_KLINE_CACHE_VERSION, "markets": {}}
    except (OSError, ValueError, TypeError):
        payload = {"version": HK_US_KLINE_CACHE_VERSION, "markets": {}}
    payload.setdefault("markets", {})[market_key] = {
        "updated_at": now_cn().isoformat(timespec="seconds"),
        "rows": {
            symbol: rows[-MODEL_KLINE_HISTORY_LIMIT:]
            for symbol, rows in sorted(rows_by_symbol.items())
            if rows
        },
    }
    try:
        HK_US_KLINE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        temp_path = HK_US_KLINE_CACHE.with_suffix(".tmp")
        temp_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        temp_path.replace(HK_US_KLINE_CACHE)
    except OSError:
        return


def _hk_us_cached_kline_is_usable(rows: list[dict], market_key: str, expected_session: dt.date) -> bool:
    if len(rows) < 32:
        return False
    try:
        last_session = dt.date.fromisoformat(str(rows[-1].get("date") or "")[:10])
        missing_sessions = session_dates(
            market_key,
            last_session + dt.timedelta(days=1),
            expected_session,
        )
    except Exception:
        return False
    return last_session == expected_session or (
        len(missing_sessions) == 1 and missing_sessions[0] == expected_session
    )


def yahoo_chart_kline(symbol: str, limit: int = MODEL_KLINE_HISTORY_LIMIT) -> list[dict]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
    params = {
        "range": "1y",
        "interval": "1d",
        "includePrePost": "false",
        "events": "div,splits",
    }
    try:
        req = urllib.request.Request(
            url + "?" + urllib.parse.urlencode(params),
            headers={"User-Agent": UA, "Accept": "application/json"},
        )
        raw = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", "ignore")
        data = json.loads(raw)
        result = ((data.get("chart") or {}).get("result") or [None])[0]
        if not result:
            return []
        timestamps = result.get("timestamp") or []
        quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
        adjusted = ((result.get("indicators") or {}).get("adjclose") or [{}])[0]
        opens = quote.get("open") or []
        highs = quote.get("high") or []
        lows = quote.get("low") or []
        closes = quote.get("close") or []
        volumes = quote.get("volume") or []
        adjusted_closes = adjusted.get("adjclose") or []
        timezone_name = (result.get("meta") or {}).get("exchangeTimezoneName")
        exchange_tz = ZoneInfo(timezone_name or "UTC")
    except Exception:
        return []

    rows = []
    for idx, ts in enumerate(timestamps):
        try:
            close = closes[idx]
            high = highs[idx]
            low = lows[idx]
            open_ = opens[idx]
            adjusted_close = adjusted_closes[idx]
        except Exception:
            continue
        if (
            close in (None, 0)
            or open_ in (None, 0)
            or high in (None, 0)
            or low in (None, 0)
            or adjusted_close in (None, 0)
        ):
            continue
        factor = safe_float(adjusted_close) / safe_float(close)
        if not math.isfinite(factor) or factor <= 0:
            continue
        adjusted_open = safe_float(open_) * factor
        adjusted_high = safe_float(high) * factor
        adjusted_low = safe_float(low) * factor
        adjusted_close_value = safe_float(adjusted_close)
        prev_close = rows[-1]["close"] if rows else adjusted_close_value
        rows.append(
            {
                "date": dt.datetime.fromtimestamp(ts, exchange_tz).date().isoformat(),
                "open": adjusted_open,
                "close": adjusted_close_value,
                "high": adjusted_high,
                "low": adjusted_low,
                "volume": safe_float(volumes[idx] if idx < len(volumes) else 0),
                "amount": 0,
                "amplitude": pct_change(adjusted_high, adjusted_low) if adjusted_low else 0,
                "change_pct": pct_change(adjusted_close_value, prev_close),
                "turnover": 0,
                "adjustment_factor": factor,
                "price_adjustment": "yahoo_adjclose_factor_v1",
                "volume_unit": "share",
            }
        )
    return rows[-limit:]


def yahoo_kline_map(
    symbols: list[str],
    limit: int = MODEL_KLINE_HISTORY_LIMIT,
    market_key: str | None = None,
    *,
    as_of: dt.datetime | None = None,
) -> dict[str, list[dict]]:
    result: dict[str, list[dict]] = {}
    unique = list(dict.fromkeys(symbols))
    if not unique:
        return result
    cached = _load_hk_us_kline_cache(market_key) if market_key in {"hk", "us"} else {}
    expected_session = (
        expected_quote_session(market_key, as_of or now_cn())
        if market_key in {"hk", "us"}
        else None
    )

    def usable(rows: list[dict]) -> bool:
        if not rows:
            return False
        if market_key not in {"hk", "us"}:
            return True
        reference_session = expected_quote_session(market_key, as_of or now_cn())
        return _hk_us_cached_kline_is_usable(rows, market_key, reference_session)

    workers = min(16, max(1, len(unique)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(yahoo_chart_kline, symbol, limit): symbol for symbol in unique}
        for future in concurrent.futures.as_completed(futures):
            symbol = futures[future]
            try:
                rows = future.result()
            except Exception:
                rows = []
            if usable(rows):
                result[symbol] = rows
    # Yahoo occasionally drops a small random subset under concurrency. Retry
    # only those symbols at low concurrency so a transient miss does not turn
    # a valid 200/300 universe into a permanently degraded snapshot.
    for _ in range(2):
        missing = [symbol for symbol in unique if symbol not in result]
        if not missing:
            break
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(missing))) as executor:
            futures = {executor.submit(yahoo_chart_kline, symbol, limit): symbol for symbol in missing}
            for future in concurrent.futures.as_completed(futures):
                symbol = futures[future]
                try:
                    rows = future.result()
                except Exception:
                    rows = []
                if usable(rows):
                    result[symbol] = rows
    if market_key in {"hk", "us"}:
        expected_session = expected_quote_session(market_key, as_of or now_cn())
        if market_key == "hk":
            # Independent provider only for the bounded residual misses. A
            # recent IPO cannot be recovered by manufacturing missing bars.
            missing = [symbol for symbol in unique if symbol not in result][:24]
            if missing:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(missing))) as executor:
                    futures = {executor.submit(hk_independent_daily_kline, symbol, limit, expected_session=expected_session): symbol for symbol in missing}
                    for future in concurrent.futures.as_completed(futures):
                        try:
                            rows = future.result()
                        except Exception:
                            rows = []
                        if usable(rows):
                            result[futures[future]] = rows
        for symbol in unique:
            if symbol in result:
                continue
            rows = cached.get(symbol) or []
            if usable(rows):
                result[symbol] = rows[-limit:]
        # Retain only the current dynamic pool. Membership is rebuilt every
        # run, so keeping every historical symbol would make the Actions cache
        # grow forever without improving the next 200/300-name score pass.
        merged_cache = {
            symbol: (result.get(symbol) or cached.get(symbol) or [])[-limit:]
            for symbol in unique
            if result.get(symbol) or cached.get(symbol)
        }
        _save_hk_us_kline_cache(market_key, merged_cache)
    return result


def _validated_provider_daily_rows(parts_rows: list, *, adjustment: str, source: str, limit: int) -> list[dict]:
    rows = []
    previous_date = None
    for parts in parts_rows:
        try:
            date = dt.date.fromisoformat(str(parts[0]))
            open_, close, high, low, volume = map(float, parts[1:6])
            if not all(math.isfinite(value) for value in (open_, close, high, low, volume)):
                return []
            if min(open_, close, high, low) <= 0 or volume < 0 or low > min(open_, close) or high < max(open_, close) or low > high or (previous_date and date <= previous_date):
                return []
        except (ValueError, TypeError, IndexError):
            return []
        previous_close = rows[-1]["close"] if rows else close
        rows.append({"date": date.isoformat(), "open": open_, "close": close, "high": high, "low": low, "volume": volume, "volume_unit": "share", "amount": 0, "amplitude": pct_change(high, low), "change_pct": pct_change(close, previous_close), "turnover": 0, "price_adjustment": adjustment, "source": source})
        previous_date = date
    return rows[-limit:]


def _parse_tencent_hk_daily(payload: dict, symbol: str, limit: int) -> list[dict]:
    normalized = canonical_dynamic_market_symbol(symbol, "hk")
    if not normalized:
        return []
    key = "hk" + normalized.split(".")[0].zfill(5)
    data = (payload.get("data") or {}).get(key) or {}
    # A raw `day` response does not certify an adjusted series.
    return _validated_provider_daily_rows(data.get("qfqday") or [], adjustment="tencent_hk_qfqday", source="Tencent HK adjusted daily", limit=limit)


def hk_independent_daily_kline(symbol: str, limit: int = MODEL_KLINE_HISTORY_LIMIT, *, expected_session: dt.date | None = None) -> list[dict]:
    normalized = canonical_dynamic_market_symbol(symbol, "hk")
    if not normalized:
        return []
    code = normalized.split(".")[0].zfill(5)
    try:
        response = market_data_get_with_retry("https://web.ifzq.gtimg.cn/appstock/app/hkfqkline/get", params={"param": f"hk{code},day,,,{limit},qfq"}, headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"}, timeout=6)
        rows = _parse_tencent_hk_daily(response.json(), normalized, limit)
        if len(rows) >= 32 and (expected_session is None or rows[-1]["date"] == expected_session.isoformat()):
            return rows
    except Exception:
        pass
    try:
        response = market_data_get_with_retry("https://push2his.eastmoney.com/api/qt/stock/kline/get", params={"secid": f"116.{code}", "klt": 101, "fqt": 1, "lmt": limit, "beg": 0, "end": "20500101", "fields1": "f1,f2,f3,f4,f5,f6", "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"}, headers={"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"}, timeout=6)
        data = response.json().get("data") or {}
        if str(data.get("code") or "").zfill(5) != code:
            return []
        rows = _validated_provider_daily_rows([row.split(",") for row in data.get("klines") or []], adjustment="eastmoney_hk_fqt1", source="Eastmoney HK adjusted daily", limit=limit)
        if expected_session is not None and (not rows or rows[-1]["date"] != expected_session.isoformat()):
            return []
        return rows
    except Exception:
        return []


def yahoo_realtime_quote(symbol: str, timeout: int = 6) -> dict:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
    params = {"range": "1d", "interval": "1m", "includePrePost": "true"}
    try:
        req = urllib.request.Request(
            url + "?" + urllib.parse.urlencode(params),
            headers={"User-Agent": UA, "Accept": "application/json"},
        )
        raw = urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")
        data = json.loads(raw)
        result = ((data.get("chart") or {}).get("result") or [None])[0]
        if not result:
            return {}
        meta = result.get("meta") or {}
        if meta.get("symbol") and str(meta["symbol"]).upper() != symbol.upper():
            return {}
        quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
        closes = quote.get("close") or []
        volumes = quote.get("volume") or []
        timestamps = result.get("timestamp") or []
    except Exception:
        return {}

    last_price = 0.0
    last_ts = 0
    last_volume = 0.0
    for idx in range(len(closes) - 1, -1, -1):
        close = closes[idx]
        if close not in (None, 0):
            last_price = safe_float(close)
            last_ts = int(timestamps[idx]) if idx < len(timestamps) else 0
            last_volume = safe_float(volumes[idx]) if idx < len(volumes) else 0.0
            break
    regular_price = safe_float(meta.get("regularMarketPrice"))
    regular_ts = int(safe_float(meta.get("regularMarketTime")))
    if regular_price > 0 and regular_ts > last_ts:
        last_price = regular_price
        last_ts = regular_ts
        last_volume = safe_float(meta.get("regularMarketVolume"))
    price = last_price or regular_price
    previous_close = safe_float(meta.get("chartPreviousClose") or meta.get("previousClose"))
    change_pct = pct_change(price, previous_close) if price and previous_close else 0.0
    session = yahoo_session_from_meta(meta)
    fetched_at = now_cn().isoformat(timespec="seconds")
    source_timestamp = last_ts or int(safe_float(meta.get("regularMarketTime")))
    source_as_of = (
        dt.datetime.fromtimestamp(source_timestamp, CN_TZ).isoformat(timespec="seconds")
        if source_timestamp
        else None
    )
    if not price:
        return {}
    return {
        "price": round(price, 4),
        "change_pct": round(change_pct, 2),
        "previous_close": previous_close,
        "currency": meta.get("currency") or "",
        "volume": last_volume or safe_float(meta.get("regularMarketVolume")),
        "volume_unit": "share",
        "session": session["session"],
        "session_label": session["label"],
        "source": "Yahoo 1m includePrePost",
        "source_as_of": source_as_of,
        "fetched_at": fetched_at,
        "updated_at": source_as_of or fetched_at,
        "security_type_evidence": [{"symbol": symbol.upper(), "source": "yahoo_chart_meta", "source_url": url, "field": "instrumentType", "raw_value": meta["instrumentType"], "retrieved_at": fetched_at}] if meta.get("instrumentType") and meta.get("symbol") else [],
    }


def yahoo_realtime_quotes(symbols: list[str]) -> dict[str, dict]:
    result: dict[str, dict] = {}
    if not symbols:
        return result
    unique = list(dict.fromkeys(symbols))
    workers = min(16, max(1, len(unique)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(yahoo_realtime_quote, symbol, 6): symbol for symbol in unique}
        for future in concurrent.futures.as_completed(futures):
            symbol = futures[future]
            try:
                quote = future.result()
            except Exception:
                quote = {}
            if quote:
                result[symbol] = quote
    for _ in range(2):
        missing = [symbol for symbol in unique if symbol not in result]
        if not missing:
            break
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(missing))) as executor:
            futures = {executor.submit(yahoo_realtime_quote, symbol, 6): symbol for symbol in missing}
            for future in concurrent.futures.as_completed(futures):
                symbol = futures[future]
                try:
                    quote = future.result()
                except Exception:
                    quote = {}
                if quote:
                    result[symbol] = quote
    return result


def yahoo_quote_freshness(
    market_key: str,
    quote: dict,
    *,
    as_of: dt.datetime | None = None,
) -> dict:
    """Judge a Yahoo quote against the latest relevant exchange session."""

    reference_time = as_of or now_cn()
    if reference_time.tzinfo is None or reference_time.utcoffset() is None:
        raise ValueError("quote freshness reference must be timezone-aware")
    expected_session = expected_quote_session(market_key, reference_time)
    result = {
        "fresh": False,
        "policy": YAHOO_QUOTE_FRESHNESS_POLICY,
        "reference_session": expected_session.isoformat(),
        "reference_phase": quote_session_phase(market_key, reference_time),
        "source_session": None,
        "reason": "SOURCE_AS_OF_MISSING",
    }
    if safe_float((quote or {}).get("price")) <= 0:
        result["reason"] = "SOURCE_PRICE_INVALID"
        return result
    source_text = quote.get("source_as_of") if isinstance(quote, dict) else None
    if not source_text:
        return result
    try:
        source_time = dt.datetime.fromisoformat(str(source_text).replace("Z", "+00:00"))
    except ValueError:
        result["reason"] = "SOURCE_AS_OF_INVALID"
        return result
    if source_time.tzinfo is None or source_time.utcoffset() is None:
        result["reason"] = "SOURCE_AS_OF_NAIVE"
        return result
    if source_time > reference_time.astimezone(source_time.tzinfo) + dt.timedelta(minutes=5):
        result["reason"] = "SOURCE_AS_OF_FUTURE"
        return result
    source_session = source_time.astimezone(MARKET_SOURCE_TIMEZONES[market_key]).date()
    result["source_session"] = source_session.isoformat()
    if source_session < expected_session:
        result["reason"] = "SOURCE_SESSION_STALE"
        return result
    source_age = reference_time.astimezone(dt.timezone.utc) - source_time.astimezone(dt.timezone.utc)
    result["source_age_seconds"] = round(source_age.total_seconds())
    if result["reference_phase"] == "regular" and source_age > dt.timedelta(minutes=20):
        result["reason"] = "SOURCE_LATENCY_EXCEEDED"
        return result
    result.update({"fresh": True, "reason": None})
    return result


def ema(values: list[float], span: int) -> list[float]:
    if not values:
        return []
    alpha = 2 / (span + 1)
    out = [values[0]]
    for value in values[1:]:
        out.append(alpha * value + (1 - alpha) * out[-1])
    return out


def macd_hist(closes: list[float]) -> list[float]:
    e12 = ema(closes, 12)
    e26 = ema(closes, 26)
    dif = [a - b for a, b in zip(e12, e26)]
    dea = ema(dif, 9)
    return [(d - signal) * 2 for d, signal in zip(dif, dea)]


def runtime_research_status() -> dict:
    status = {
        "czsc": {"installed": False, "version": None, "mode": "builtin-lightweight"},
        "uzi_skill": {"installed": True, "mode": "methodology-weighted", "repo": "wbh604/UZI-Skill"},
        "serenity_skill": serenity_skill_status(),
    }
    try:
        import czsc  # type: ignore

        status["czsc"] = {
            "installed": True,
            "version": getattr(czsc, "__version__", "unknown"),
            "mode": "optional-runtime-detected",
        }
    except Exception:
        pass
    return status


def serenity_skill_status() -> dict:
    skill_file = SERENITY_SKILL_DIR / "SKILL.md"
    references = SERENITY_SKILL_DIR / "references"
    reference_files = []
    if references.exists():
        reference_files = sorted(path.name for path in references.iterdir() if path.is_file())[:8]
    return {
        "installed": skill_file.exists(),
        "mode": "built-in-lens",
        "skill_metadata_detected": skill_file.exists(),
        "references": reference_files,
    }


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def pct_change(current: float, base: float) -> float:
    if not base:
        return 0.0
    return (current / base - 1) * 100


def czsc_structure_score(kline: list[dict]) -> dict:
    if len(kline) < 45:
        return {"score": 0.0, "signals": [], "warnings": [], "metrics": {}}
    closes = [x["close"] for x in kline]
    highs = [x["high"] for x in kline]
    lows = [x["low"] for x in kline]
    last = kline[-1]
    ma20 = mean(closes[-20:])
    ma30 = mean(closes[-30:])
    ma60 = mean(closes[-60:]) if len(closes) >= 60 else mean(closes)
    box_high = max(highs[-45:-10])
    box_low = min(lows[-45:-10])
    recent_low = min(lows[-8:])
    pct_20d = pct_change(closes[-1], closes[-21]) if len(closes) >= 21 else 0
    score = 0.0
    signals: list[str] = []
    warnings: list[str] = []
    if closes[-1] > ma20 > ma30:
        score += 12
        signals.append("CZSC近似: 日线趋势维持在 MA20/MA30 上方")
    if ma30 >= ma60 * 0.985:
        score += 7
        signals.append("CZSC近似: 中期均线未走坏，适合两周窗口")
    if closes[-1] > box_high * 1.01 and recent_low > box_high * 0.97:
        score += 16
        signals.append("CZSC近似: 突破中枢后回踩未破")
    elif box_low <= closes[-1] <= box_high and closes[-1] > (box_low + box_high) / 2:
        score += 6
        signals.append("CZSC近似: 中枢上半区震荡，等待向上离开")
    if pct_20d > 35:
        score -= 14
        warnings.append(f"20日涨幅 {pct_20d:.1f}%，两周追高风险上升")
    if closes[-1] < ma20 * 0.97:
        score -= 12
        warnings.append("跌破 MA20，未来两周趋势延续性不足")
    return {
        "score": round(score, 2),
        "signals": signals[:4],
        "warnings": warnings[:4],
        "metrics": {
            "ma20": round(ma20, 3),
            "ma30": round(ma30, 3),
            "ma60": round(ma60, 3),
            "box_high_45d": round(box_high, 3),
            "box_low_45d": round(box_low, 3),
            "pct_20d": round(pct_20d, 2),
        },
    }


def uzi_risk_score(candidate: dict, quote: dict, risk_flags: list[str], market_key: str) -> dict:
    score = 0.0
    reasons: list[str] = []
    warnings: list[str] = []
    change = quote.get("change_pct", 0.0)
    pct_5d = quote.get("pct_5d", 0.0)
    vol_ratio = quote.get("vol_ratio", 0.0)
    amount_yi = quote.get("amount_yi", 0.0)
    if 0 <= pct_5d <= (14 if market_key == "us" else 10):
        score += 8
        reasons.append("UZI风控: 近5日未明显透支，仍有两周弹性")
    if change > (12 if market_key == "us" else 8.5):
        score -= 12
        warnings.append("UZI风控: 单日涨幅过大，疑似已被抢跑")
    if pct_5d > (28 if market_key == "us" else 18):
        score -= 14
        warnings.append("UZI风控: 5日涨幅过热，避免追高接盘")
    if vol_ratio and vol_ratio > 3.5:
        score -= 8
        warnings.append("UZI风控: 量能异常放大，分歧风险升高")
    if market_key == "a_share" and amount_yi and amount_yi < 3:
        score -= 8
        warnings.append("UZI风控: A股成交额偏低，承接不足")
    if len(risk_flags) >= 3:
        score -= 8
        warnings.append("UZI风控: 风险标签过多")
    if not warnings:
        score += 6
        reasons.append("UZI风控: 未触发杀猪盘/过热式硬拦截")
    return {"score": round(score, 2), "signals": reasons[:4], "warnings": warnings[:4]}


def uzi_panel_score(candidate: dict, quote: dict, chan: dict, czsc: dict, risk_flags: list[str], market_key: str) -> dict:
    """Lightweight UZI-Skill style investor-panel scoring for a two-week entry."""
    metrics = chan.get("metrics") or {}
    lens = candidate.get("lens") or {}
    setup_flags = metrics.get("setup_flags") or []
    distance_ma10 = safe_float(metrics.get("distance_ma10_pct"))
    distance_ma20 = safe_float(metrics.get("distance_ma20_pct"))
    pct_5d = safe_float(quote.get("pct_5d"))
    change = safe_float(quote.get("change_pct"))
    amount_yi = safe_float(quote.get("amount_yi"))
    vol_ratio = safe_float(quote.get("vol_ratio"))
    score = 0.0
    signals: list[str] = []
    warnings: list[str] = []
    votes = {"bull": 0, "neutral": 0, "bear": 0}

    if setup_flags:
        score += 16
        votes["bull"] += 2
        signals.append("UZI评审团: 买点纪律通过，存在二买/三买或回踩确认")
    else:
        score -= 16
        votes["bear"] += 2
        warnings.append("UZI评审团: 没有明确买点确认，容易变成情绪追涨")

    if -2 <= distance_ma10 <= 6 and distance_ma20 > -3:
        score += 12
        votes["bull"] += 1
        signals.append("UZI评审团: 买入价靠近持股线，未来2周风控半径可控")
    elif distance_ma10 > (9 if market_key != "us" else 11):
        score -= 14
        votes["bear"] += 1
        warnings.append(f"UZI评审团: 买入价偏离 MA10 {distance_ma10:.1f}%，性价比下降")
    else:
        votes["neutral"] += 1

    amount_floor = 3.0 if market_key == "a_share" else 0.0
    if market_key != "a_share" or amount_yi >= amount_floor:
        score += 8
        votes["bull"] += 1
        signals.append("UZI评审团: 流动性承接达到最低要求")
    else:
        score -= 12
        votes["bear"] += 1
        warnings.append("UZI评审团: 成交额不足，真实买入后滑点和回撤风险偏高")

    if 0.75 <= vol_ratio <= 2.8:
        score += 7
        votes["bull"] += 1
        signals.append("UZI评审团: 量能温和，未出现失控式爆量")
    elif vol_ratio > 3.5:
        score -= 12
        votes["bear"] += 1
        warnings.append("UZI评审团: 爆量分歧，可能是派发或一致性过热")

    if pct_5d > (20 if market_key == "us" else 14) or change > (12 if market_key == "us" else 8.8):
        score -= 16
        votes["bear"] += 2
        warnings.append("UZI评审团: 价格已被抢跑，不符合指定价买入后再赚两周的钱")
    elif -3 <= pct_5d <= (12 if market_key != "us" else 18):
        score += 10
        votes["bull"] += 1
        signals.append("UZI评审团: 近5日涨幅未透支，仍有两周赔率")

    if lens:
        if safe_float(lens.get("catalyst")) >= 5 or safe_float(lens.get("customer")) >= 6:
            score += 7
            votes["bull"] += 1
            signals.append("UZI评审团: 产业催化或客户链路能支撑两周持有叙事")
        if safe_float(lens.get("financing")) < 0:
            score -= 10
            votes["bear"] += 1
            warnings.append("UZI评审团: 融资/稀释压力削弱两周上涨质量")

    if len(risk_flags) >= 4:
        score -= 12
        votes["bear"] += 1
        warnings.append("UZI评审团: 风险标签过多，宁可少赚也不追")
    elif len(risk_flags) <= 1:
        score += 6
        votes["bull"] += 1
        signals.append("UZI评审团: 风险标签少，满足保守买入偏好")

    return {
        "score": round(score, 2),
        "signals": signals[:5],
        "warnings": warnings[:5],
        "votes": votes,
        "summary": f"多 {votes['bull']} / 中 {votes['neutral']} / 空 {votes['bear']}",
    }


def chan_signal(kline: list[dict]) -> dict:
    if len(kline) < 32:
        return {
            "score": 0,
            "signals": [],
            "warnings": ["K线样本不足，缠论结构信号降权"],
            "metrics": {},
        }

    closes = [x["close"] for x in kline]
    lows = [x["low"] for x in kline]
    highs = [x["high"] for x in kline]
    vols = [x["volume"] for x in kline]
    last = kline[-1]
    ma5 = mean(closes[-5:])
    ma10 = mean(closes[-10:])
    ma20 = mean(closes[-20:])
    ma30 = mean(closes[-30:])
    hist = macd_hist(closes)
    distance_ma5 = pct_change(last["close"], ma5)
    distance_ma10 = pct_change(last["close"], ma10)
    distance_ma20 = pct_change(last["close"], ma20)
    pct_3d = pct_change(last["close"], closes[-4]) if len(closes) >= 4 else 0.0
    pct_5d = pct_change(last["close"], closes[-6]) if len(closes) >= 6 else 0.0
    pct_10d = pct_change(last["close"], closes[-11]) if len(closes) >= 11 else 0.0
    day_range = max(last["high"] - last["low"], 0.001)
    close_position = (last["close"] - last["low"]) / day_range
    upper_shadow_pct = pct_change(last["high"], last["close"])
    last_change = last.get("change_pct", 0.0)

    score = 0.0
    signals: list[str] = []
    warnings: list[str] = []
    setup_flags: list[str] = []

    if ma5 > ma10:
        score += 6
        signals.append("女上位: MA5 在 MA10 之上")
    if last["close"] > ma5 > ma10 > ma20:
        score += 8
        signals.append("多头排列: 收盘价站上 MA5/10/20")
    if last["close"] >= ma10 * 0.985:
        score += 6
        signals.append("持股线: 未有效跌破 MA10")
    else:
        warnings.append("收盘价跌破 MA10，两周趋势风险偏高")
        score -= 10

    recent_pullback = min(lows[-6:-1]) <= ma10 * 1.025
    recover_ma5 = last["close"] > ma5 and last["close"] > closes[-2]
    if ma5 > ma10 and recent_pullback and recover_ma5:
        score += 22
        setup_flags.append("second_buy")
        signals.append("二买近似: 多头后回踩 MA5/MA10 并重新收回")

    box_high = max(highs[-25:-5])
    box_low = min(lows[-25:-5])
    recent_low = min(lows[-5:])
    if last["close"] > box_high * 1.01 and recent_low > box_high * 0.985:
        score += 18
        setup_flags.append("third_buy")
        signals.append("三买近似: 突破近 20 日中枢后回试不破")
    elif last["close"] >= max(highs[-21:-1]) * 0.995:
        score += 2
        warnings.append("只接近或突破 20 日高点，未出现明确回踩确认")

    if len(hist) > 28:
        prev_window = list(range(max(0, len(lows) - 28), max(0, len(lows) - 12)))
        recent_window = list(range(max(0, len(lows) - 12), len(lows)))
        if prev_window and recent_window:
            prev_low_i = min(prev_window, key=lambda i: lows[i])
            recent_low_i = min(recent_window, key=lambda i: lows[i])
            if lows[recent_low_i] <= lows[prev_low_i] * 1.01 and hist[recent_low_i] > hist[prev_low_i]:
                score += 9
                signals.append("MACD背驰改善: 低点附近绿柱力度收敛")

    if len(hist) > 8 and last["close"] >= max(highs[-21:-1]) * 0.995:
        if hist[-1] < hist[-2] < hist[-3] and hist[-1] > 0:
            score -= 12
            warnings.append("新高附近 MACD 柱缩短，谨防短线顶背驰")

    if last["volume"] > 0 and mean(vols[-6:-1]) > 0:
        vol_ratio = last["volume"] / mean(vols[-6:-1])
        if 1.05 <= vol_ratio <= 2.6:
            score += min(8, vol_ratio * 3)
            signals.append(f"量能确认: 较 5 日均量 {vol_ratio:.1f} 倍")
        elif vol_ratio > 2.6:
            warnings.append("放量偏猛，次日容易分歧")
            score -= min(18, (vol_ratio - 2.6) * 5)
    else:
        vol_ratio = 0

    if not setup_flags:
        score -= 16
        warnings.append("没有二买/三买确认，容易变成追涨交易")
    if distance_ma10 > 9:
        score -= min(26, (distance_ma10 - 9) * 2.2)
        warnings.append(f"偏离 MA10 {distance_ma10:.1f}%，追高风险上升")
    elif 0 <= distance_ma10 <= 5:
        score += 8
        signals.append("成本位置: 距 MA10 不远，两周风控更可控")
    if pct_5d > 18:
        score -= min(24, (pct_5d - 18) * 1.2)
        warnings.append(f"5 日累计涨幅 {pct_5d:.1f}%，短线兑现压力偏大")
    if last_change >= 18.5:
        score -= 14
        warnings.append("信号日接近涨停，次日追高性价比下降")
    if upper_shadow_pct > 3.5 and close_position < 0.68:
        score -= 10
        warnings.append("上影线较长，资金分歧偏大")

    return {
        "score": round(score, 2),
        "signals": signals[:6],
        "warnings": warnings[:5],
        "metrics": {
            "ma5": round(ma5, 3),
            "ma10": round(ma10, 3),
            "ma20": round(ma20, 3),
            "ma30": round(ma30, 3),
            "box_high": round(box_high, 3),
            "box_low": round(box_low, 3),
            "volume_ratio_5d": round(vol_ratio, 2),
            "distance_ma5_pct": round(distance_ma5, 2),
            "distance_ma10_pct": round(distance_ma10, 2),
            "distance_ma20_pct": round(distance_ma20, 2),
            "pct_3d": round(pct_3d, 2),
            "pct_5d": round(pct_5d, 2),
            "pct_10d": round(pct_10d, 2),
            "close_position": round(close_position, 2),
            "upper_shadow_pct": round(upper_shadow_pct, 2),
            "setup_flags": setup_flags,
            "last_kline_date": last["date"],
        },
    }


def theme_score(reason: str) -> tuple[float, list[str]]:
    hits = [kw for kw in THEME_KEYWORDS if kw in reason]
    return min(22.0, len(hits) * 4.5), hits


def quote_near_limit_up(quote: dict) -> bool:
    price = safe_float(quote.get("price", quote.get("entry_price")))
    limit_up = safe_float(quote.get("limit_up"))
    return price > 0 and limit_up > 0 and price >= limit_up * 0.995


def preliminary_score(hot: dict, quote: dict, dragon: dict | None) -> dict:
    reason = hot.get("reason") or ""
    t_score, tags = theme_score(reason)
    amount_yi = quote["amount_wan"] / 10000
    turnover = quote["turnover_pct"]
    change_pct = quote["change_pct"]
    score = 0.0
    if 1.5 <= change_pct <= 7.5:
        score += 14 + change_pct * 1.1
    elif 7.5 < change_pct <= 11:
        score += 18 - (change_pct - 7.5) * 1.4
    elif 11 < change_pct <= 16:
        score += 8 - (change_pct - 11) * 1.8
    elif change_pct > 16:
        score -= min(22, (change_pct - 16) * 2.8)
    else:
        score += max(change_pct, -6) * 1.2
    score += min(max(math.log10(max(amount_yi, 0.2)) * 12, 0), 24)
    score += max(0, 14 - abs(turnover - 9) * 0.9)
    if 0.8 <= quote["vol_ratio"] <= 2.4:
        score += 8 - abs(quote["vol_ratio"] - 1.4) * 2
    elif quote["vol_ratio"] > 2.4:
        score -= min(16, (quote["vol_ratio"] - 2.4) * 5)
    score += t_score

    dtb_net = 0.0
    if dragon:
        dtb_net = dragon.get("net_buy_wan", 0.0)
        if dtb_net > 0:
            score += min(math.log10(dtb_net + 1) * 4.8, 18)
        else:
            score -= 8

    risk_flags = []
    if quote_near_limit_up(quote):
        risk_flags.append("信号日涨停，次日追高风险")
        score -= 12
        if abs(quote["open"] - quote["limit_up"]) < 0.02 and abs(quote["low"] - quote["limit_up"]) < 0.02:
            risk_flags.append("一字涨停，次日可买性差")
            score -= 22
    board = a_share_board(str(hot.get("code") or quote.get("code") or ""))
    if change_pct >= 18.5:
        risk_flags.append("20cm 大涨后，两周持有回撤风险高")
        score -= 12
    elif board in {"sh_main", "sz_main"} and change_pct >= 9.5:
        risk_flags.append("10cm 涨停后，隔日接力不确定")
        score -= 8
    if turnover > 24:
        risk_flags.append("换手过高，分歧剧烈")
        score -= 14
    elif turnover > 18:
        risk_flags.append("换手偏高，次日易分歧")
        score -= 7
    if amount_yi < 2:
        risk_flags.append("成交额不足 2 亿")
        score -= 8
    if quote["float_mcap_yi"] > 2500 and t_score < 9:
        risk_flags.append("流通市值偏大，涨幅弹性受限")
        score -= 22
    elif quote["float_mcap_yi"] > 1300 and t_score < 9:
        risk_flags.append("流通市值偏大，涨幅弹性受限")
        score -= 12

    return {
        "pre_score": round(score, 2),
        "theme_tags": tags,
        "theme_score": round(t_score, 2),
        "dragon_net_wan": round(dtb_net, 1),
        "risk_flags": risk_flags,
    }


def candidate_confidence(score: float, risk_count: int, market_risk: str) -> int:
    confidence = 50 + (score - 82) * 0.24
    confidence -= min(risk_count * 2.7, 18)
    if market_risk == "medium":
        confidence -= 5
    elif market_risk == "high":
        confidence -= 12
    return int(max(35, min(90, round(confidence))))


def estimate_range(confidence: int, technical: float, theme: float, risk_count: int) -> dict:
    if confidence < 58:
        low, high = -6.0, 3.0
    else:
        low = max(-5.0, -3.2 + (confidence - 60) * 0.05 - risk_count * 0.35)
        high = 3.2 + (confidence - 58) * 0.28 + technical * 0.035 + theme * 0.06
        high = min(high, 18.0)
    return {
        "low_pct": round(low, 1),
        "high_pct": round(high, 1),
        "text": f"{low:+.1f}% ~ {high:+.1f}%",
    }


def estimate_horizon_range(
    kline: list[dict],
    market_key: str,
    horizon_trade_days: int,
    *,
    confidence: int | float = 50,
    risk_count: int = 0,
) -> dict:
    """Return an explainable volatility band, never a calibrated forecast."""

    if horizon_trade_days not in {2, 10}:
        raise ValueError("horizon_trade_days must be 2 or 10")
    close_points = [
        (str(row.get("date") or "").strip() or None, safe_float(row.get("close")))
        for row in (kline or [])
        if isinstance(row, dict)
    ]
    close_points = [(date, value) for date, value in close_points if value > 0]
    closes = [value for _, value in close_points]
    returns = [pct_change(current, previous) for previous, current in zip(closes, closes[1:]) if previous > 0]
    recent = returns[-20:]
    default_daily_vol = {"a_share": 1.8, "hk": 1.6, "us": 2.2}.get(market_key, 2.0)
    if len(recent) >= 5:
        average = mean(recent)
        variance = mean([(value - average) ** 2 for value in recent])
        daily_vol = clamp(math.sqrt(max(variance, 0.0)), 0.4, 6.0)
        trend = clamp(mean(recent[-10:]), -1.0, 1.0) * 0.12
    else:
        daily_vol = default_daily_vol
        trend = 0.0
    # Rule confidence is deliberately heavily shrunk; it is not a learned
    # expected-return estimate and cannot justify an all-positive interval.
    confidence_drift = clamp((safe_float(confidence) - 50.0) * 0.004, -0.12, 0.16)
    center = (trend + confidence_drift) * horizon_trade_days
    width = 1.28 * daily_vol * math.sqrt(horizon_trade_days)
    width += max(0, int(risk_count)) * 0.12 * math.sqrt(horizon_trade_days)
    market_cap = {"a_share": 22.0, "hk": 24.0, "us": 30.0}.get(market_key, 25.0)
    low = clamp(min(center - width, -0.35 * width), -market_cap, market_cap)
    high = clamp(max(center + width, 0.35 * width), -market_cap, market_cap)
    if high <= low:
        high = min(market_cap, low + 0.1)
    result = {
        "contract_version": HORIZON_RANGE_CONTRACT_VERSION,
        "low_pct": round(low, 1),
        "high_pct": round(high, 1),
        "text": f"{low:+.1f}% ~ {high:+.1f}%",
        "horizon_trade_days": horizon_trade_days,
        "method_id": HORIZON_RANGE_METHOD_ID,
        "calibrated": False,
        "source_observations": len(recent),
    }
    # One return observation spans two closes. Publish the exact date window
    # only when every required source point carries a valid ISO trade date;
    # an unavailable date is omitted rather than guessed from generation time.
    if recent:
        source_points = close_points[-(len(recent) + 1):]
        source_dates = [date for date, _ in source_points]
        try:
            parsed_dates = [dt.date.fromisoformat(date or "") for date in source_dates]
        except ValueError:
            parsed_dates = []
        if len(parsed_dates) == len(source_points) and parsed_dates == sorted(parsed_dates):
            result["source_window_start_date"] = parsed_dates[0].isoformat()
            result["source_window_end_date"] = parsed_dates[-1].isoformat()
    return result


def attach_horizon_ranges(candidate: dict, market_key: str) -> dict:
    confidence = candidate.get("recommendation_degree", candidate.get("confidence", 50))
    risk_count = len(candidate.get("risk_flags") or []) + int(candidate.get("hard_risk_count") or 0)
    kline = candidate.get("kline") or []
    two_day = estimate_horizon_range(
        kline,
        market_key,
        2,
        confidence=confidence,
        risk_count=risk_count,
    )
    ten_day = estimate_horizon_range(
        kline,
        market_key,
        10,
        confidence=confidence,
        risk_count=risk_count,
    )
    candidate["estimated_2d_range"] = two_day
    candidate["estimated_10d_range"] = ten_day
    candidate["estimated_2w_range"] = dict(ten_day)
    return candidate


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def serenity_alpha_profile(candidate: dict) -> dict:
    lens = candidate.get("lens") or {}
    bottleneck = safe_float(lens.get("bottleneck"))
    upstream = safe_float(lens.get("upstream"))
    capex = safe_float(lens.get("capex"))
    customer = safe_float(lens.get("customer"))
    smallcap = safe_float(lens.get("smallcap"))
    financing = safe_float(lens.get("financing"))
    catalyst = safe_float(lens.get("catalyst"))
    certainty = clamp((bottleneck + capex + max(customer, 0)) / 6, 0, 5)
    clarity = clamp((bottleneck + upstream) / 4, 0, 5)
    purity = clamp((bottleneck + upstream + max(smallcap, 0)) / 6, 0, 5)
    elasticity = clamp((max(smallcap, 0) + bottleneck + max(catalyst, 0)) / 6, 0, 5)
    timeframe = clamp((max(catalyst, 0) + capex + max(financing, 0)) / 6, 0, 5)
    score = round(mean([certainty, clarity, purity, elasticity, timeframe]) * 20, 2)
    rating = "强" if score >= 80 else "中" if score >= 60 else "弱" if score >= 40 else "无"
    warnings = []
    if certainty < 2.5:
        warnings.append("Serenity Skill: 需求或卡位确定性不足")
    if timeframe < 2.5:
        warnings.append("Serenity Skill: relabel 时间窗不够清晰")
    if financing <= 1:
        warnings.append("Serenity Skill: 融资/稀释压力需要验证")
    return {
        "score": score,
        "rating": rating,
        "dimensions": {
            "certainty": round(certainty, 2),
            "clarity": round(clarity, 2),
            "purity": round(purity, 2),
            "elasticity": round(elasticity, 2),
            "timeframe": round(timeframe, 2),
        },
        "warnings": warnings,
    }


def serenity_lens_score(candidate: dict) -> tuple[float, list[str], list[str], dict]:
    lens = candidate.get("lens") or {}
    score = 0.0
    reasons: list[str] = []
    risks: list[str] = []
    bottleneck = safe_float(lens.get("bottleneck"))
    upstream = safe_float(lens.get("upstream"))
    capex = safe_float(lens.get("capex"))
    customer = safe_float(lens.get("customer"))
    smallcap = safe_float(lens.get("smallcap"))
    financing = safe_float(lens.get("financing"))
    catalyst = safe_float(lens.get("catalyst"))

    score += bottleneck * 2.3 + upstream * 1.8 + capex * 1.8 + customer * 1.4 + smallcap * 1.1
    score += financing * 1.4 + catalyst * 1.3
    alpha = serenity_alpha_profile(candidate)
    score += alpha["score"] * 0.22
    if bottleneck >= 8:
        reasons.append("Serenity因子: 上游瓶颈/稀缺供给突出")
    if upstream >= 7:
        reasons.append("Serenity因子: 位于 AI capex 更上游环节")
    if capex >= 8:
        reasons.append("Serenity因子: 直接受益数据中心/AI capex")
    if customer >= 7:
        reasons.append("Serenity因子: 具备头部客户或潜在 Mag7 链路")
    if smallcap >= 6:
        reasons.append("Serenity因子: 市值弹性相对更高")
    if catalyst >= 6:
        reasons.append("Serenity因子: 存在量产/合同/政策/指数等催化线索")
    if alpha["score"] >= 60:
        reasons.append(f"Serenity Skill: alpha五维评级{alpha['rating']}，分数 {alpha['score']:.1f}")
    risks.extend(alpha["warnings"])
    if financing < 0:
        risks.append("Serenity风险: 融资质量/稀释压力较弱")
        score += financing * 2.0
    elif financing <= 2:
        risks.append("Serenity风险: 需重点跟踪 ATM/稀释或债务压力")
        score -= 4
    return round(score, 2), reasons, risks, alpha


def serenity_confidence(score: float, risk_count: int, market_key: str) -> int:
    base = 48 + (score - 82) * 0.27
    base -= min(risk_count * 3.2, 20)
    if market_key in ("hk", "us"):
        base -= 1
    return int(max(35, min(90, round(base))))


def serenity_estimate_range(confidence: int, score: float, risk_count: int, market_key: str) -> dict:
    if confidence < 58:
        low, high = (-8.0, 4.0) if market_key == "us" else (-6.0, 3.2)
    else:
        vol_boost = 1.2 if market_key == "us" else 0.4
        low = -4.2 - risk_count * 0.45 - vol_boost
        high = 4.0 + (confidence - 58) * 0.34 + max(score - 90, 0) * 0.045 + vol_boost
        high = min(high, 24.0 if market_key == "us" else 18.0)
    return {"low_pct": round(low, 1), "high_pct": round(high, 1), "text": f"{low:+.1f}% ~ {high:+.1f}%"}


def quote_from_kline(kline: list[dict]) -> dict:
    if not kline:
        return {}
    last = kline[-1]
    closes = [row["close"] for row in kline]
    volumes = [row.get("volume", 0) for row in kline]
    return {
        "price": last["close"],
        "change_pct": last.get("change_pct", 0.0),
        "volume": last.get("volume", 0.0),
        "vol_ratio": (last.get("volume", 0.0) / mean(volumes[-6:-1])) if mean(volumes[-6:-1]) > 0 else 0,
        "pct_5d": pct_change(closes[-1], closes[-6]) if len(closes) >= 6 else 0,
        "pct_10d": pct_change(closes[-1], closes[-11]) if len(closes) >= 11 else 0,
    }


def attach_dynamic_market_percentiles(candidates: list[dict]) -> None:
    """Attach comparable within-market factors without mixing HKD and USD."""

    for metric_key, output_key in (
        ("amount", "market_liquidity_percentile"),
        ("market_cap", "market_cap_percentile"),
    ):
        values = sorted(
            {
                safe_float((candidate.get("recall_metrics") or {}).get(metric_key))
                for candidate in candidates
                if safe_float((candidate.get("recall_metrics") or {}).get(metric_key)) > 0
            }
        )
        if not values:
            continue
        denominator = max(1, len(values) - 1)
        rank_by_value = {value: rank / denominator for rank, value in enumerate(values)}
        for candidate in candidates:
            value = safe_float((candidate.get("recall_metrics") or {}).get(metric_key))
            if value > 0:
                candidate[output_key] = round(rank_by_value[value], 4)


def daily_bar_source_as_of(market_key: str, date_text: str | None) -> str | None:
    """Return an explicit exchange-local close timestamp for a daily bar."""
    try:
        day = dt.date.fromisoformat(str(date_text or ""))
    except ValueError:
        return None
    timezone = ZoneInfo("America/New_York") if market_key == "us" else ZoneInfo("Asia/Hong_Kong")
    return dt.datetime.combine(day, dt.time(16, 0), tzinfo=timezone).isoformat(timespec="seconds")


def compact_kline(kline: list[dict], limit: int = 32) -> list[dict]:
    rows = []
    for row in kline[-limit:]:
        rows.append(
            {
                "date": row.get("date"),
                "open": round(safe_float(row.get("open")), 4),
                "high": round(safe_float(row.get("high")), 4),
                "low": round(safe_float(row.get("low")), 4),
                "close": round(safe_float(row.get("close")), 4),
                "volume": round(safe_float(row.get("volume")), 2),
                "change_pct": round(safe_float(row.get("change_pct")), 2),
                **{key: row[key] for key in ("volume_unit", "price_adjustment", "amount") if key in row},
            }
        )
    return rows


def live_stock_payload(market_key: str, code: str) -> dict:
    if not code:
        raise ValueError("缺少股票代码")
    if market_key == "a_share":
        quote = (tencent_quote([code]) or {}).get(code) or {}
        kline = stock_kline(code, 70)
        if not quote and not kline:
            raise ValueError("实时行情源暂不可用")
        latest = kline[-1] if kline else {}
        price = safe_float(quote.get("price")) or safe_float(latest.get("close"))
        change_pct = safe_float(quote.get("change_pct")) or safe_float(latest.get("change_pct"))
        realtime = quote.get("realtime") or {}
        fetched_at = realtime.get("fetched_at") or now_cn().isoformat(timespec="seconds")
        return {
            "ok": True,
            "market": market_key,
            "code": code,
            "name": quote.get("name", ""),
            "price": price,
            "current_price": price,
            "realtime_price": price,
            "change_pct": change_pct,
            "current_change_pct": change_pct,
            "volume": safe_float(quote.get("volume")) or safe_float(latest.get("volume")),
            "volume_unit": quote.get("volume_unit") or realtime.get("volume_unit") or "lot",
            "session_label": realtime.get("session_label", "实时/延时"),
            "source": realtime.get("source", "Tencent realtime quote"),
            "source_as_of": realtime.get("source_as_of"),
            "fetched_at": fetched_at,
            "updated_at": realtime.get("source_as_of") or fetched_at,
            "kline": compact_kline(kline, 70),
        }
    kline = yahoo_chart_kline(code, 90)
    realtime = yahoo_realtime_quote(code)
    if not realtime and not kline:
        raise ValueError("实时行情源暂不可用")
    latest = kline[-1] if kline else {}
    price = safe_float(realtime.get("price")) or safe_float(latest.get("close"))
    change_pct = safe_float(realtime.get("change_pct")) or safe_float(latest.get("change_pct"))
    fetched_at = realtime.get("fetched_at") or now_cn().isoformat(timespec="seconds")
    return {
        "ok": True,
        "market": market_key,
        "code": code,
        "name": realtime.get("name", ""),
        "price": price,
        "current_price": price,
        "realtime_price": price,
        "change_pct": change_pct,
        "current_change_pct": change_pct,
        "volume": safe_float(realtime.get("volume")) or safe_float(latest.get("volume")),
        "volume_unit": realtime.get("volume_unit") or "share",
        "session_label": realtime.get("session_label", "实时/延时"),
        "source": realtime.get("source", "Yahoo chart quote"),
        "source_as_of": realtime.get("source_as_of"),
        "fetched_at": fetched_at,
        "updated_at": realtime.get("source_as_of") or fetched_at,
        "kline": compact_kline(kline, 70),
    }


def score_serenity_candidates(
    market_key: str,
    candidates: list[dict],
    *,
    as_of: dt.datetime | None = None,
) -> dict:
    policy = SERENITY_MARKET_POLICY.get(market_key, SERENITY_MARKET_POLICY["hk"])
    input_count = len(candidates)
    security_excluded_symbols = []
    accepted = []
    for candidate in candidates:
        classification = security_identity.assess_security(candidate, market_key)
        candidate["security_classification"] = classification
        if not classification["eligible"]:
            security_excluded_symbols.append(candidate["symbol"])
        else:
            accepted.append(candidate)
    candidates = accepted
    freshness_as_of = as_of or now_cn()
    if market_key in {"hk", "us"}:
        attach_dynamic_market_percentiles(candidates)
    symbols = [item["symbol"] for item in candidates]
    if market_key in ("hk", "us"):
        # The two datasets are independent. Fetching them concurrently cuts a
        # 500-name scheduled run roughly in half without increasing either
        # endpoint's own bounded worker pool.
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            realtime_future = executor.submit(yahoo_realtime_quotes, symbols)
            kline_future = executor.submit(
                yahoo_kline_map,
                symbols,
                MODEL_KLINE_HISTORY_LIMIT,
                market_key,
                as_of=as_of,
            )
            realtime_map = realtime_future.result()
            kline_map = kline_future.result()
    else:
        realtime_map = {}
        kline_map = {}
    # An explicit historical/as-of evaluation stays immutable. Live reads use
    # the completion clock, since bounded retries may outlast the old start
    # clock's future-skew allowance. Provider clocks are never rewritten.
    if as_of is None:
        freshness_as_of = now_cn()
    freshness_by_symbol = {
        symbol: yahoo_quote_freshness(
            market_key,
            realtime_map.get(symbol) or {},
            as_of=freshness_as_of,
        )
        for symbol in symbols
    }
    expected_kline_session = (
        expected_quote_session(market_key, freshness_as_of)
        if market_key in {"hk", "us"}
        else None
    )
    final = []
    input_failures = []
    for candidate in candidates:
        symbol = candidate["symbol"]
        source_evidence = (realtime_map.get(symbol) or {}).get("security_type_evidence") or []
        if source_evidence:
            candidate["security_type_evidence"] = [*(candidate.get("security_type_evidence") or []), *source_evidence]
        classification = security_identity.assess_security(candidate, market_key)
        candidate["security_classification"] = classification
        if not classification["eligible"]:
            security_excluded_symbols.append(symbol)
            continue
        if market_key == "a_share":
            kline = stock_kline(symbol)
        else:
            kline = kline_map.get(symbol) or []
            if not _hk_us_cached_kline_is_usable(
                kline, market_key, expected_kline_session
            ):
                historical_kline = cached_market_kline(market_key, symbol)
                kline = (
                    historical_kline
                    if _hk_us_cached_kline_is_usable(
                        historical_kline, market_key, expected_kline_session
                    )
                    else []
                )
        if len(kline) < 32:
            input_failures.append({"symbol": symbol, "reason": "DAILY_HISTORY_INCOMPLETE_OR_STALE", "required_bars": 32, "valid_bar_count": len(kline), "expected_session": str(expected_kline_session), "retained_source_quote": realtime_map.get(symbol) or {}, "listing_history": _listing_history_eligibility(candidate, market_key)})
            continue
        quote = quote_from_kline(kline)
        if not quote or quote["price"] <= 0:
            continue
        realtime = dict(realtime_map.get(symbol) or {}) if market_key in ("hk", "us") else {}
        freshness = freshness_by_symbol.get(symbol) or {}
        if realtime:
            realtime.update(
                {
                    "stale": not bool(freshness.get("fresh")),
                    "freshness_policy": freshness.get("policy"),
                    "freshness_reference_session": freshness.get("reference_session"),
                    "freshness_source_session": freshness.get("source_session"),
                    "freshness_reason": freshness.get("reason"),
                }
            )
        fresh_realtime = realtime if freshness.get("fresh") else {}
        entry_price = safe_float(fresh_realtime.get("price")) or quote["price"]
        current_change_pct = safe_float(fresh_realtime.get("change_pct")) if fresh_realtime else quote["change_pct"]
        fallback_source_as_of = daily_bar_source_as_of(market_key, kline[-1].get("date"))
        fallback_fetched_at = now_cn().isoformat(timespec="seconds")
        live_quote = {
            **quote,
            "price": entry_price,
            "entry_price": entry_price,
            "current_price": entry_price,
            "change_pct": current_change_pct,
            "current_change_pct": current_change_pct,
            "realtime": realtime
            or {
                "price": quote["price"],
                "change_pct": quote["change_pct"],
                "session": market_session(market_key)["session"],
                "session_label": market_session(market_key)["label"],
                "source": "Daily kline fallback",
                "source_as_of": fallback_source_as_of,
                "fetched_at": fallback_fetched_at,
                "updated_at": fallback_source_as_of or fallback_fetched_at,
                "volume_unit": "share",
            },
        }
        chan = chan_signal(kline)
        czsc = czsc_structure_score(kline)
        metrics = chan.get("metrics") or {}
        lens_score, lens_reasons, lens_risks, alpha_profile = serenity_lens_score(candidate)
        setup_flags = metrics.get("setup_flags") or []
        risk_flags = list(lens_risks) + chan["warnings"] + czsc["warnings"]
        if not classification["verified"]:
            risk_flags.append("证券类型缺少新鲜供应商证据，仅通过名称排除筛查")
        uzi = uzi_risk_score(candidate, {**live_quote, "amount_yi": 0}, risk_flags, market_key)
        uzi_panel = uzi_panel_score(candidate, {**live_quote, "amount_yi": 0}, chan, czsc, risk_flags, market_key)
        risk_flags.extend(uzi_panel["warnings"])
        risk_flags.extend(uzi["warnings"])
        total = (
            lens_score * (policy["lens_weight"] * 0.85)
            + chan["score"] * (policy["chan_weight"] * 0.65)
            + czsc["score"] * 0.7
            + uzi["score"] * 1.2
            + uzi_panel["score"] * 1.45
        )
        hard_risks = 0
        if not setup_flags:
            hard_risks += 1
        if metrics.get("distance_ma10_pct", 0) > policy["ma10_limit"]:
            hard_risks += 1
            risk_flags.append("偏离 MA10 过大，不适合追涨")
        if quote["pct_5d"] > policy["pct5_limit"]:
            hard_risks += 1
            risk_flags.append(f"5日涨幅 {quote['pct_5d']:.1f}%，短线兑现压力高")
        if current_change_pct > policy["change_limit"]:
            hard_risks += 1
            risk_flags.append("实时涨幅过大，当前价格追高风险")
        if quote["vol_ratio"] > 3:
            risk_flags.append("放量过猛，容易出现分歧")
            total -= 5
        if hard_risks:
            total -= hard_risks * policy["hard_penalty"]
        confidence = serenity_confidence(total, len(risk_flags), market_key)
        est = serenity_estimate_range(confidence, total, len(risk_flags), market_key)
        stop_loss = entry_price * (0.925 if market_key == "us" else 0.94)
        take_profit = entry_price * (1 + min(est["high_pct"], 12) / 100)
        reasons = []
        if market_key in {"hk", "us"}:
            reasons.append(
                "动态召回: "
                + " / ".join(candidate.get("recall_routes") or ["liquidity"])
                + f"；召回优先分 {safe_float(candidate.get('recall_priority_score')):.1f}"
            )
        reasons.extend(lens_reasons[:4])
        if candidate.get("themes"):
            reasons.append("产业链主题: " + "、".join(candidate["themes"][:4]))
        reasons.extend(chan["signals"][:4])
        reasons.extend(czsc["signals"][:3])
        reasons.extend(uzi_panel["signals"][:3])
        reasons.extend(uzi["signals"][:2])
        reasons.append(f"实时买入价: {entry_price:.3f}，{live_quote['realtime']['session_label']} {current_change_pct:+.2f}%；5日 {quote['pct_5d']:+.2f}%，未来2周观察")
        final.append(
            {
                "code": symbol,
                "symbol": symbol,
                "name": candidate["name"],
                "market_key": market_key,
                "role": candidate.get("role", ""),
                "english_name": candidate.get("english_name"),
                "security_type_evidence": candidate.get("security_type_evidence") or [],
                "security_classification": classification,
                "price": round(entry_price, 3),
                "entry_price": round(entry_price, 3),
                "signal_price": round(quote["price"], 3),
                "change_pct": round(current_change_pct, 2),
                "signal_change_pct": round(quote["change_pct"], 2),
                "current_change_pct": round(current_change_pct, 2),
                "realtime": live_quote["realtime"],
                "quote_freshness": freshness,
                "amount_yi": 0,
                "amount_local": safe_float((candidate.get("recall_metrics") or {}).get("amount")),
                "amount_currency": (candidate.get("recall_metrics") or {}).get("amount_currency"),
                "market_liquidity_percentile": candidate.get("market_liquidity_percentile"),
                "market_cap_local": nullable_float((candidate.get("recall_metrics") or {}).get("market_cap")),
                "market_cap_percentile": candidate.get("market_cap_percentile"),
                "turnover_pct": safe_float((candidate.get("recall_metrics") or {}).get("turnover_pct")),
                "vol_ratio": round(quote["vol_ratio"], 2),
                "float_mcap_yi": 0,
                "dynamic_recall_score": candidate.get("recall_priority_score"),
                "source": candidate.get("source"),
                "sources": list(candidate.get("sources") or [candidate.get("source")]),
                "observed_at": candidate.get("observed_at"),
                "recall_routes": list(candidate.get("recall_routes") or []),
                "selection_route": candidate.get("selection_route"),
                "recall_metrics": dict(candidate.get("recall_metrics") or {}),
                "reason_tags": "、".join(candidate.get("themes") or []),
                "theme_tags": candidate.get("themes") or [],
                "candidate_lineage": candidate.get("candidate_lineage"),
                "score": round(total, 2),
                "pre_score": lens_score,
                "chan_score": chan["score"],
                "czsc_score": czsc["score"],
                "uzi_score": uzi["score"],
                "uzi_panel_score": uzi_panel["score"],
                "uzi_panel": uzi_panel,
                "setup_flags": setup_flags,
                "hard_risk_count": hard_risks,
                "confidence": confidence,
                "recommendation_degree": confidence,
                "estimated_2w_range": est,
                "estimated_2d_range": est,
                "stop_loss": round(stop_loss, 3),
                "take_profit_reference": round(take_profit, 3),
                "dragon_net_wan": 0,
                "dragon_reason": "",
                "reasons": reasons[:8],
                "risk_flags": risk_flags[:7],
                "kline": compact_kline(kline),
                "chan": chan,
                "czsc": czsc,
                "uzi": uzi,
                "serenity": {
                    "score": lens_score,
                    "role": candidate.get("role", ""),
                    "principles": lens_reasons,
                    "risks": lens_risks,
                    "alpha_profile": alpha_profile,
                    "policy": policy,
                },
            }
        )
    final.sort(key=lambda item: (item.get("hard_risk_count", 0), -item["confidence"], -item["score"]))
    for legacy_rank, candidate in enumerate(final, 1):
        candidate["legacy_rank"] = legacy_rank
    requested_count = input_count
    quote_count = len(final)
    realtime_count = sum(1 for symbol in symbols if (freshness_by_symbol.get(symbol) or {}).get("fresh"))
    stale_realtime_symbols = [
        symbol
        for symbol in symbols
        if safe_float((realtime_map.get(symbol) or {}).get("price")) > 0
        and not (freshness_by_symbol.get(symbol) or {}).get("fresh")
    ]
    quote_coverage = round(quote_count / requested_count, 4) if requested_count else 0.0
    realtime_coverage = round(realtime_count / requested_count, 4) if requested_count else 0.0
    warning_codes: list[str] = []
    if requested_count == 0:
        quote_status = "unavailable"
        reason_codes = ["QUOTE_INPUT_EMPTY"]
    elif quote_count == 0:
        quote_status = "unavailable"
        reason_codes = ["YAHOO_QUOTE_UNAVAILABLE"]
    elif quote_coverage < DYNAMIC_MARKET_MIN_SCORE_COVERAGE:
        quote_status = "partial"
        reason_codes = ["YAHOO_QUOTE_PARTIAL"]
    else:
        quote_status = "available"
        reason_codes = []
        if quote_count < requested_count:
            warning_codes.append("YAHOO_QUOTE_PARTIAL_WITHIN_TOLERANCE")
    if realtime_coverage < DYNAMIC_MARKET_MIN_SCORE_COVERAGE:
        reason_codes.append("YAHOO_REALTIME_PARTIAL")
    elif realtime_count < requested_count:
        warning_codes.append("YAHOO_REALTIME_PARTIAL_WITHIN_TOLERANCE")
    if stale_realtime_symbols:
        if realtime_coverage < DYNAMIC_MARKET_MIN_SCORE_COVERAGE:
            reason_codes.append("YAHOO_REALTIME_STALE")
        else:
            warning_codes.append("YAHOO_REALTIME_STALE_WITHIN_TOLERANCE")
    freshness_reference_session = (
        expected_quote_session(market_key, freshness_as_of).isoformat()
        if market_key in {"hk", "us"}
        else None
    )
    return {
        "candidates": final,
        "raw_pool_size": requested_count,
        "scored_size": quote_count,
        "quote_health": {
            "status": quote_status,
            "source": "Yahoo Finance 1m includePrePost + daily chart",
            "requested_count": requested_count,
            "quote_count": quote_count,
            "realtime_count": realtime_count,
            "stale_realtime_count": len(stale_realtime_symbols),
            "stale_realtime_symbols": stale_realtime_symbols,
            "quote_coverage": quote_coverage,
            "realtime_coverage": realtime_coverage,
            "freshness_policy": YAHOO_QUOTE_FRESHNESS_POLICY,
            "freshness_reference_session": freshness_reference_session,
            "reason_codes": reason_codes,
            "warning_codes": warning_codes,
            "security_excluded_symbols": security_excluded_symbols,
            "missing_input_symbols": [item["symbol"] for item in input_failures],
            "input_failures": input_failures,
        },
    }


def candidate_is_executable(candidate: dict) -> bool:
    if str(candidate.get("execution_state") or "").upper() in {"BLOCK", "BLOCKED"}:
        return False
    return not any(
        str(gate.get("status") or "").upper() == "BLOCK"
        for gate in (candidate.get("decision_gates") or [])
        if isinstance(gate, dict)
    )


def _remaining_in_legacy_order(candidates: list[dict], primary: dict) -> list[dict]:
    return [candidate for candidate in candidates if candidate is not primary]


def make_serenity_decision(
    candidates: list[dict],
    market_key: str,
    quote_health: dict | None = None,
    pool_health: dict | None = None,
) -> dict:
    legacy_order = list(candidates)
    if pool_health and str(pool_health.get("status") or "").lower() != "healthy":
        return {
            "action": "NO_TRADE",
            "title": "动态候选池降级，暂停推荐",
            "message": f"{market_key.upper()} 本轮市场发现、召回或评分覆盖不完整；保留研究结果但不生成可执行推荐。",
            "primary": None,
            "blocked_candidate": legacy_order[0] if legacy_order else None,
            "watchlist": legacy_order[:8],
            "data_state": "DEGRADED",
            "blocker_codes": ["POOL_COVERAGE_INSUFFICIENT"],
        }
    if not legacy_order:
        return {
            "action": "NO_TRADE",
            "title": "无推荐",
            "message": "该市场没有足够完整的行情或结构信号，未来2周暂不推荐。",
            "primary": None,
            "watchlist": [],
            "data_state": "DEGRADED",
            "blocker_codes": ["NO_CANDIDATES"],
        }
    if quote_health is not None:
        quote_status = str(quote_health.get("status") or "").lower()
        quote_coverage = safe_float(quote_health.get("quote_coverage"))
        realtime_coverage = safe_float(
            quote_health.get("realtime_coverage", quote_coverage)
        )
        if quote_status not in {"available", "partial"} or quote_coverage < 0.98 or realtime_coverage < 0.98:
            return {
                "action": "NO_TRADE",
                "title": "行情覆盖不足，暂停推荐",
                "message": (
                    f"{market_key.upper()} 候选池有效行情覆盖 "
                    f"{quote_coverage * 100:.1f}%、分钟行情覆盖 "
                    f"{realtime_coverage * 100:.1f}%，未同时达到 98% 安全门槛。"
                ),
                "primary": None,
                "blocked_candidate": legacy_order[0],
                "watchlist": legacy_order[:8],
                "data_state": "DEGRADED",
                "blocker_codes": ["QUOTE_COVERAGE_INSUFFICIENT"],
            }
    executable = [candidate for candidate in legacy_order if candidate_is_executable(candidate)]
    if not executable:
        return {
            "action": "NO_TRADE",
            "title": "无推荐",
            "message": "候选股均被客观行情、K线完整性或可交易性门控拦截。",
            "primary": None,
            "blocked_candidate": legacy_order[0],
            "watchlist": legacy_order[:8],
            "data_state": "DEGRADED",
            "blocker_codes": ["OBJECTIVE_GATE_BLOCKED"],
        }
    primary = executable[0]
    blockers: list[str] = []
    blocker_codes: list[str] = []
    threshold = SERENITY_MARKET_POLICY.get(market_key, SERENITY_MARKET_POLICY["hk"])["threshold"]
    if primary["confidence"] < threshold:
        blockers.append(f"推荐度低于 {threshold}")
        blocker_codes.append("CONFIDENCE_BELOW_THRESHOLD")
    if primary.get("hard_risk_count", 0) >= 2:
        blockers.append("硬风险项过多")
        blocker_codes.append("HARD_RISK_COUNT")
    if primary["estimated_2w_range"]["low_pct"] <= (-7.0 if market_key == "us" else -5.5):
        blockers.append("预估下行空间偏大")
        blocker_codes.append("DOWNSIDE_TOO_LARGE")
    if len(primary["risk_flags"]) >= 4:
        blockers.append("风险标签过多")
        blocker_codes.append("RISK_FLAGS_EXCESSIVE")
    if blockers:
        return {
            "action": "NO_TRADE",
            "title": "无推荐",
            "message": "；".join(blockers),
            "primary": None,
            "blocked_candidate": primary,
            "watchlist": legacy_order[:8],
            "data_state": "READY",
            "blocker_codes": blocker_codes,
        }
    return {
        "action": "BUY_CANDIDATE",
        "title": "两周推荐",
        "message": "实时买入价、UZI评审团、CZSC结构和产业链因子同时通过两周上涨阈值。",
        "primary": primary,
        "watchlist": _remaining_in_legacy_order(legacy_order, primary)[:8],
        "data_state": "READY",
        "blocker_codes": [],
    }


def quote_health_contract(requested_count: int, quote_count: int, failed: bool = False) -> dict:
    coverage = round(quote_count / requested_count, 4) if requested_count else 0.0
    if failed:
        status = "unavailable"
        reason_codes = ["TENCENT_QUOTE_UNAVAILABLE"]
    elif requested_count == 0:
        status = "unavailable"
        reason_codes = ["QUOTE_INPUT_EMPTY"]
    elif quote_count < requested_count:
        status = "partial"
        reason_codes = ["TENCENT_QUOTE_PARTIAL"]
    else:
        status = "available"
        reason_codes = []
    return {
        "status": status,
        "source": "Tencent realtime quote",
        "requested_count": requested_count,
        "quote_count": quote_count,
        "quote_coverage": coverage,
        "reason_codes": reason_codes,
    }


def score_candidates(signal_date: str, hot_rows: list[dict], market: dict) -> dict:
    codes = list(dict.fromkeys(row.get("code") for row in hot_rows if row.get("code")))
    quote_failed = False
    try:
        quotes = tencent_quote(codes)
    except Exception:
        quotes = {}
        quote_failed = True
    quotes = {
        code: quote
        for code, quote in quotes.items()
        if isinstance(quote, dict) and safe_float(quote.get("price")) > 0
    }
    quote_health = quote_health_contract(len(codes), len(quotes), failed=quote_failed)
    dragon_map = daily_dragon_tiger(signal_date) if quotes else {}

    preliminary = []
    for hot in hot_rows:
        code = hot.get("code") or ""
        quote = quotes.get(code)
        if not quote:
            continue
        name = quote["name"]
        pre = preliminary_score(hot, quote, dragon_map.get(code))
        screen_eligible = bool(
            a_share_board(code)
            and "ST" not in name.upper()
            and "退" not in name
            and not name.upper().startswith(("N", "C"))
            and not code.startswith(("8", "4", "9"))
        )
        if not screen_eligible:
            pre["risk_flags"] = [*pre["risk_flags"], "基础行情有效，但证券暂不满足深度研究可交易性"]
        preliminary.append({"hot": hot, "quote": quote, "screen_eligible": screen_eligible, **pre})

    preliminary.sort(key=lambda item: item["pre_score"], reverse=True)
    dual_low_batch = run_dual_low_analysis([item["quote"] for item in preliminary])
    base_scored_size = len(preliminary)
    kline_map = a_share_kline_map([item["quote"]["code"] for item in preliminary])
    technical_items: list[dict] = []
    for item in preliminary:
        quote = item["quote"]
        code = quote["code"]
        kline = overlay_a_share_quote_bar(kline_map.get(code) or [], quote)
        kline_complete = len(kline) >= 32
        chan = chan_signal(kline)
        czsc = czsc_structure_score(kline)
        screen_score = (
            item["pre_score"] * 0.75
            + chan["score"] * 0.55
            + czsc["score"] * 0.75
            - (18.0 if not kline_complete else 0.0)
        )
        technical_items.append(
            {
                **item,
                "kline": kline,
                "chan": chan,
                "czsc": czsc,
                "screen_score": round(screen_score, 2),
                "technical_kline_complete": kline_complete,
            }
        )

    technical_items.sort(
        key=lambda item: (item["screen_score"], item["pre_score"]),
        reverse=True,
    )
    for screen_rank, item in enumerate(technical_items, 1):
        item["screen_rank"] = screen_rank

    final = []
    max_kline_checks = int(os.environ.get("CHAN_MAX_KLINE_CHECKS", str(A_SHARE_DEEP_SCORE_LIMIT)))
    deep_eligible_items = [
        item
        for item in technical_items
        if item["screen_eligible"] and item["technical_kline_complete"]
    ]
    deep_items = deep_eligible_items[: max(0, max_kline_checks)]
    for item in deep_items:
        quote = item["quote"]
        code = quote["code"]
        kline = item["kline"]
        chan = item["chan"]
        czsc = item["czsc"]
        metrics = chan.get("metrics") or {}
        serenity_candidate = SERENITY_A_BY_CODE.get(code)
        if serenity_candidate:
            serenity_score, serenity_reasons, serenity_risks, serenity_alpha = serenity_lens_score(serenity_candidate)
        else:
            serenity_score, serenity_reasons, serenity_risks, serenity_alpha = 0.0, [], [], {}
        risk_flags = list(item["risk_flags"]) + serenity_risks + chan["warnings"] + czsc["warnings"]
        quote_for_uzi = {
            "change_pct": quote["change_pct"],
            "current_change_pct": quote.get("current_change_pct", quote["change_pct"]),
            "price": quote["price"],
            "entry_price": quote["price"],
            "pct_5d": metrics.get("pct_5d", 0.0),
            "vol_ratio": quote["vol_ratio"],
            "amount_yi": quote["amount_wan"] / 10000,
        }
        uzi = uzi_risk_score(serenity_candidate or {}, quote_for_uzi, risk_flags, "a_share")
        uzi_panel = uzi_panel_score(serenity_candidate or {}, quote_for_uzi, chan, czsc, risk_flags, "a_share")
        risk_flags.extend(uzi_panel["warnings"])
        risk_flags.extend(uzi["warnings"])
        total = (
            item["pre_score"] * 0.75
            + chan["score"] * 0.55
            + czsc["score"] * 0.75
            + serenity_score * 0.45
            + uzi["score"] * 1.2
            + uzi_panel["score"] * 1.55
        )
        setup_flags = metrics.get("setup_flags") or []
        hard_risks = 0
        if not setup_flags:
            hard_risks += 1
        if metrics.get("distance_ma10_pct", 0) > 10:
            hard_risks += 1
        if quote_near_limit_up(quote):
            hard_risks += 1
        if quote["turnover_pct"] > 24:
            hard_risks += 1
        if quote["vol_ratio"] > 3:
            hard_risks += 1
        if quote["turnover_pct"] > 24 and quote["change_pct"] >= 19:
            risk_flags.append("20cm 高换手，仅适合观察分歧承接")
        if hard_risks:
            total -= hard_risks * 8
        confidence = candidate_confidence(total, len(risk_flags), market.get("risk", "unknown"))
        est = estimate_range(confidence, chan["score"] + czsc["score"], item["theme_score"] + serenity_score, len(risk_flags))
        stop_loss = max(quote["limit_down"], quote["price"] * 0.94)
        take_profit = quote["price"] * (1 + min(est["high_pct"], 18) / 100)
        reasons = []
        reasons.extend(serenity_reasons[:3])
        if item["theme_tags"]:
            reasons.append("题材命中: " + "、".join(item["theme_tags"][:5]))
        if item["dragon_net_wan"] > 0:
            reasons.append(f"龙虎榜净买入约 {item['dragon_net_wan']:.0f} 万")
        reasons.extend(chan["signals"][:4])
        reasons.extend(czsc["signals"][:3])
        reasons.extend(uzi_panel["signals"][:3])
        reasons.extend(uzi["signals"][:2])
        reasons.append(
            f"实时买入价: {quote['price']:.2f}，{quote['realtime']['session_label']} {quote['change_pct']:+.2f}%；成交 {quote['amount_wan']/10000:.1f} 亿，未来2周观察"
        )
        final.append(
            {
                "code": code,
                "name": quote["name"],
                "price": quote["price"],
                "entry_price": quote["entry_price"],
                "signal_price": quote["last_close"],
                "change_pct": quote["change_pct"],
                "current_change_pct": quote["current_change_pct"],
                "signal_change_pct": quote["change_pct"],
                "realtime": quote["realtime"],
                "amount_yi": round(quote["amount_wan"] / 10000, 2),
                "turnover_pct": quote["turnover_pct"],
                "vol_ratio": quote["vol_ratio"],
                "float_mcap_yi": quote["float_mcap_yi"],
                "limit_up": quote["limit_up"],
                "limit_down": quote["limit_down"],
                "fundamentals": quote.get("fundamentals") or {},
                "analysis_projects": {
                    "dual_low": dual_low_batch["by_code"].get(
                        code,
                        dual_low_unavailable("a_share", "MODEL_RESULT_MISSING"),
                    )
                },
                "reason_tags": item["hot"].get("reason", ""),
                "theme_tags": item["theme_tags"],
                "candidate_lineage": item["hot"].get("candidate_lineage"),
                "score": round(total, 2),
                "pre_score": item["pre_score"],
                "screen_score": item["screen_score"],
                "screen_rank": item["screen_rank"],
                "score_tier": "deep_legacy",
                "chan_score": chan["score"],
                "czsc_score": czsc["score"],
                "serenity_score": serenity_score,
                "uzi_score": uzi["score"],
                "uzi_panel_score": uzi_panel["score"],
                "uzi_panel": uzi_panel,
                "setup_flags": setup_flags,
                "hard_risk_count": hard_risks,
                "confidence": confidence,
                "recommendation_degree": confidence,
                "estimated_2w_range": est,
                "estimated_2d_range": est,
                "stop_loss": round(stop_loss, 2),
                "take_profit_reference": round(take_profit, 2),
                "dragon_net_wan": item["dragon_net_wan"],
                "dragon_reason": (dragon_map.get(code) or {}).get("reason", ""),
                "reasons": reasons[:7],
                "risk_flags": risk_flags[:6],
                "kline": compact_kline(kline),
                "chan": chan,
                "czsc": czsc,
                "uzi": uzi,
                "serenity": {
                    "score": serenity_score,
                    "role": serenity_candidate.get("role", "") if serenity_candidate else "",
                    "principles": serenity_reasons,
                    "risks": serenity_risks,
                    "alpha_profile": serenity_alpha,
                },
            }
        )

    final.sort(
        key=lambda item: (
            item.get("hard_risk_count", 0),
            -item["confidence"],
            -item["score"],
        )
    )
    for legacy_rank, candidate in enumerate(final, 1):
        candidate["legacy_rank"] = legacy_rank
    deep_by_code = {str(item.get("code") or ""): item for item in final}
    research_candidates: list[dict] = []
    for item in technical_items:
        quote = item["quote"]
        code = str(quote.get("code") or "")
        if code in deep_by_code:
            research_candidates.append(deep_by_code[code])
            continue
        chan = item["chan"]
        czsc = item["czsc"]
        technical_risks = list(dict.fromkeys([
            *item.get("risk_flags", []),
            *chan.get("warnings", []),
            *czsc.get("warnings", []),
        ]))
        research_candidates.append(
            {
                "code": code,
                "name": quote.get("name"),
                "price": quote.get("price"),
                "entry_price": quote.get("entry_price", quote.get("price")),
                "signal_price": quote.get("last_close"),
                "change_pct": quote.get("change_pct"),
                "current_change_pct": quote.get("current_change_pct", quote.get("change_pct")),
                "signal_change_pct": quote.get("change_pct"),
                "realtime": quote.get("realtime") or {},
                "amount_yi": round(safe_float(quote.get("amount_wan")) / 10000, 2),
                "turnover_pct": quote.get("turnover_pct"),
                "vol_ratio": quote.get("vol_ratio"),
                "float_mcap_yi": quote.get("float_mcap_yi"),
                "limit_up": quote.get("limit_up"),
                "limit_down": quote.get("limit_down"),
                "fundamentals": quote.get("fundamentals") or {},
                "analysis_projects": {
                    "dual_low": dual_low_batch["by_code"].get(
                        code,
                        dual_low_unavailable("a_share", "MODEL_RESULT_MISSING"),
                    )
                },
                "reason_tags": item["hot"].get("reason", ""),
                "theme_tags": item.get("theme_tags") or [],
                "candidate_lineage": item["hot"].get("candidate_lineage"),
                # This row has real quote + technical evidence, but deliberately
                # has no fabricated Legacy recommendation, Serenity or UZI score.
                "score": None,
                "pre_score": item.get("pre_score"),
                "screen_score": item.get("screen_score"),
                "screen_rank": item.get("screen_rank"),
                "score_tier": "technical_only",
                "technical_screen_eligible": bool(item.get("screen_eligible")),
                "legacy_complete": False,
                "deep_scored": False,
                "chan_score": chan.get("score"),
                "czsc_score": czsc.get("score"),
                "setup_flags": (chan.get("metrics") or {}).get("setup_flags") or [],
                "confidence": None,
                "recommendation_degree": None,
                "dragon_net_wan": item.get("dragon_net_wan"),
                "dragon_reason": (dragon_map.get(code) or {}).get("reason", ""),
                "reasons": [
                    "已完成全召回池技术预筛；本轮因 K 线或交易性门禁未进入 Legacy 深度评分。"
                ],
                "risk_flags": technical_risks[:6],
                "kline": compact_kline(item.get("kline") or []),
                "chan": chan,
                "czsc": czsc,
            }
        )
    return {
        "candidates": final,
        "research_candidates": research_candidates,
        "raw_pool_size": len(hot_rows),
        "scored_size": len(final),
        "base_scored_size": base_scored_size,
        "technical_attempted_size": base_scored_size,
        "technical_scored_size": len(technical_items),
        "technical_kline_complete_size": sum(
            1 for item in technical_items if item["technical_kline_complete"]
        ),
        "technical_kline_coverage": round(
            sum(1 for item in technical_items if item["technical_kline_complete"])
            / base_scored_size,
            4,
        )
        if base_scored_size
        else 0.0,
        "deep_eligible_size": len(deep_eligible_items),
        "deep_attempted_size": len(deep_items),
        "deep_scored_size": len(final),
        "deep_kline_coverage": round(len(final) / len(deep_items), 4) if deep_items else 0.0,
        "dragon_count": len(dragon_map),
        "quote_health": quote_health,
        "analysis_models": {"dual_low": dual_low_batch["metadata"]},
    }


def a_share_pool_health(
    broad_rows: list[dict],
    *,
    event_count: int = 0,
    cached_count: int = 0,
    quote_count: int = 0,
    technical_attempted_count: int = 0,
    technical_completed_count: int = 0,
    deep_eligible_count: int = 0,
    deep_attempted_count: int = 0,
    deep_completed_count: int = 0,
    deep_score_limit: int = A_SHARE_DEEP_SCORE_LIMIT,
    merged_count: int | None = None,
    recall_coverage: dict | None = None,
    min_broad_pool_count: int = A_SHARE_MIN_BROAD_POOL_COUNT,
    min_quote_coverage: float = A_SHARE_MIN_QUOTE_COVERAGE,
    min_technical_score_coverage: float = A_SHARE_MIN_TECHNICAL_SCORE_COVERAGE,
    min_deep_score_coverage: float = A_SHARE_MIN_DEEP_SCORE_COVERAGE,
) -> dict:
    broad_pool_count = len(broad_rows)
    if merged_count is None:
        merged_count = broad_pool_count + max(0, int(event_count)) + max(0, int(cached_count))
    merged_pool_count = max(0, int(merged_count))
    quote_count = max(0, int(quote_count))
    technical_attempted_count = max(0, int(technical_attempted_count))
    technical_completed_count = max(0, min(int(technical_completed_count), technical_attempted_count))
    deep_eligible_count = max(0, min(int(deep_eligible_count), technical_completed_count))
    deep_score_limit = max(0, int(deep_score_limit))
    deep_attempted_count = max(0, int(deep_attempted_count))
    deep_completed_count = max(0, min(int(deep_completed_count), deep_attempted_count))
    quote_coverage = (
        round(min(1.0, quote_count / merged_pool_count), 4)
        if merged_pool_count
        else 0.0
    )
    deep_score_coverage = (
        round(deep_completed_count / deep_attempted_count, 4)
        if deep_attempted_count
        else 0.0
    )
    technical_score_coverage = (
        round(technical_completed_count / technical_attempted_count, 4)
        if technical_attempted_count
        else 0.0
    )
    deep_eligibility_target_count = min(deep_score_limit, technical_completed_count)
    deep_eligibility_coverage = (
        round(deep_eligible_count / deep_eligibility_target_count, 4)
        if deep_eligibility_target_count
        else 0.0
    )
    reason_codes: list[str] = []
    recall_coverage = dict(recall_coverage or {})
    target_value = recall_coverage.get("target_count")
    selected_value = recall_coverage.get("selected_count")
    target_count = int(A_SHARE_RECALL_TARGET if target_value is None else target_value)
    selected_count = int(merged_pool_count if selected_value is None else selected_value)
    board_shortfalls = dict(recall_coverage.get("board_shortfalls") or {})
    if broad_pool_count < min_broad_pool_count:
        reason_codes.append("BROAD_POOL_BELOW_MINIMUM")
    if selected_count < target_count:
        reason_codes.append("POOL_TARGET_NOT_MET")
    if board_shortfalls:
        reason_codes.append("BOARD_QUOTA_PARTIAL")
        board_coverage = recall_coverage.get("board_coverage") or {}
        if any(int(board_coverage.get(board) or 0) == 0 for board in A_SHARE_BOARD_TARGETS):
            reason_codes.append("CORE_BOARD_MISSING")
    if merged_pool_count == 0:
        reason_codes.append("MERGED_POOL_EMPTY")
    elif quote_coverage < min_quote_coverage:
        reason_codes.append("QUOTE_COVERAGE_BELOW_MINIMUM")
    if (
        technical_attempted_count != quote_count
        or technical_attempted_count == 0
        or technical_score_coverage < min_technical_score_coverage
    ):
        reason_codes.append("A_SHARE_TECHNICAL_COVERAGE_BELOW_MINIMUM")
    expected_deep_attempted = min(deep_score_limit, deep_eligible_count)
    if (
        deep_eligibility_target_count == 0
        or deep_eligibility_coverage < min_deep_score_coverage
        or deep_attempted_count != expected_deep_attempted
        or deep_attempted_count == 0
        or deep_score_coverage < min_deep_score_coverage
    ):
        reason_codes.append("A_SHARE_DEEP_SCORE_COVERAGE_BELOW_MINIMUM")
    return {
        "contract_version": A_SHARE_POOL_HEALTH_CONTRACT_VERSION,
        "status": "degraded" if reason_codes else "healthy",
        "reason_codes": reason_codes,
        "broad_pool_count": broad_pool_count,
        "merged_pool_count": merged_pool_count,
        "quote_count": quote_count,
        "quote_coverage": quote_coverage,
        "min_broad_pool_count": min_broad_pool_count,
        "min_quote_coverage": min_quote_coverage,
        "technical_attempted_count": technical_attempted_count,
        "technical_completed_count": technical_completed_count,
        "technical_score_coverage": technical_score_coverage,
        "min_technical_score_coverage": min_technical_score_coverage,
        "deep_eligible_count": deep_eligible_count,
        "deep_eligibility_target_count": deep_eligibility_target_count,
        "deep_eligibility_coverage": deep_eligibility_coverage,
        "min_deep_eligibility_coverage": min_deep_score_coverage,
        "deep_attempted_count": deep_attempted_count,
        "expected_deep_attempted_count": expected_deep_attempted,
        "deep_completed_count": deep_completed_count,
        "deep_score_coverage": deep_score_coverage,
        "min_deep_score_coverage": min_deep_score_coverage,
        "deep_score_limit": deep_score_limit,
        "target_count": target_count,
        "selected_count": selected_count,
        "recall_coverage": round(selected_count / target_count, 4) if target_count else 0.0,
        "board_targets": recall_coverage.get("board_targets") or dict(A_SHARE_BOARD_TARGETS),
        "board_coverage": recall_coverage.get("board_coverage") or {},
        "board_shortfalls": board_shortfalls,
        "route_targets": recall_coverage.get("route_targets") or dict(A_SHARE_ROUTE_TARGETS),
        "route_counts": recall_coverage.get("route_counts") or {},
        "route_shortfalls": recall_coverage.get("route_shortfalls") or {},
        "route_hit_counts": recall_coverage.get("route_hit_counts") or {},
        "backfill_count": int(recall_coverage.get("backfill_count") or 0),
    }


def dynamic_market_pool_health(
    market_key: str,
    coverage: dict,
    quote_health: dict,
    *,
    scored_count: int,
    as_of: dt.datetime | None = None,
) -> dict:
    """Fail closed when a HK/US discovery or full-score stage is incomplete."""

    target = {"hk": HK_RECALL_TARGET, "us": US_RECALL_TARGET}[market_key]
    minimum = DYNAMIC_MARKET_MIN_ELIGIBLE[market_key]
    selected = int(coverage.get("recall_selected_size") or 0)
    eligible = int(coverage.get("eligible_discovery_size") or 0)
    raw = int(coverage.get("raw_discovery_size") or 0)
    manifest = coverage.get("recall_manifest") or []
    origin = str(coverage.get("universe_origin") or "")
    requested = int(quote_health.get("requested_count") or 0)
    quote_count = int(quote_health.get("quote_count") or 0)
    realtime_count = int(quote_health.get("realtime_count") or 0)
    quote_coverage = round(quote_count / selected, 4) if selected else 0.0
    realtime_coverage = round(realtime_count / selected, 4) if selected else 0.0
    score_coverage = round(max(0, int(scored_count)) / selected, 4) if selected else 0.0
    reason_codes: list[str] = []
    warning_codes: list[str] = []

    if origin == DYNAMIC_MARKET_CACHE_ORIGIN:
        reason_codes.append("DYNAMIC_DISCOVERY_CACHE_USED")
    elif origin != DYNAMIC_MARKET_ORIGIN:
        reason_codes.append("DYNAMIC_RECALL_CONTRACT_INCOMPLETE")
    if not coverage.get("discovery_pagination_complete"):
        reason_codes.append("DYNAMIC_DISCOVERY_PARTIAL")
    source_as_of = coverage.get("discovery_source_as_of")
    source_time_count = int(coverage.get("selected_source_time_count") or 0)
    source_fresh_count = int(coverage.get("selected_source_fresh_count") or 0)
    source_fresh_coverage = round(source_fresh_count / selected, 4) if selected else 0.0
    expected_session = expected_quote_session(market_key, as_of or now_cn())
    if not source_as_of or source_time_count == 0:
        # A fresh Yahoo quote can validate an already selected symbol, but it
        # cannot prove that a timestamp-free ranking was rebuilt this session.
        # Keep such fallback discoveries research-only and retry the source.
        reason_codes.append("DYNAMIC_DISCOVERY_SOURCE_TIME_UNAVAILABLE")
    elif coverage.get("discovery_expected_session") != expected_session.isoformat():
        reason_codes.append("DYNAMIC_DISCOVERY_STALE")
    elif source_fresh_coverage < DYNAMIC_MARKET_MIN_SCORE_COVERAGE:
        reason_codes.append("DYNAMIC_DISCOVERY_STALE")
    if raw < eligible or eligible < selected:
        reason_codes.append("DYNAMIC_RECALL_CONTRACT_INCOMPLETE")
    if eligible < minimum:
        reason_codes.append("DYNAMIC_DISCOVERY_BELOW_MINIMUM")
    if selected != target or coverage.get("recall_target") != target:
        reason_codes.append("DYNAMIC_RECALL_TARGET_NOT_MET")
    manifest_symbols = [str(row.get("symbol") or "") for row in manifest if isinstance(row, dict)]
    manifest_valid = bool(
        len(manifest) == selected
        and len(manifest_symbols) == selected
        and len(set(manifest_symbols)) == selected
        and all(
            row.get("recall_rank") == index
            and safe_float(row.get("recall_score")) >= 0
            and row.get("primary_route")
            and row.get("source")
            and row.get("observed_at")
            and isinstance(row.get("recall_routes"), list)
            and bool(row.get("recall_routes"))
            and isinstance(row.get("recall_metrics"), dict)
            for index, row in enumerate(manifest, 1)
            if isinstance(row, dict)
        )
    )
    if not manifest_valid:
        reason_codes.append("DYNAMIC_RECALL_MANIFEST_INVALID")
    route_counts = coverage.get("route_counts") or {}
    if sum(int(value or 0) for value in route_counts.values()) != selected:
        reason_codes.append("DYNAMIC_RECALL_CONTRACT_INCOMPLETE")
    if coverage.get("route_shortfalls"):
        warning_codes.append("DYNAMIC_ROUTE_QUOTA_PARTIAL")
    if requested != selected or quote_coverage < DYNAMIC_MARKET_MIN_SCORE_COVERAGE:
        reason_codes.append("DYNAMIC_QUOTE_COVERAGE_BELOW_MINIMUM")
    if score_coverage < DYNAMIC_MARKET_MIN_SCORE_COVERAGE:
        reason_codes.append("DYNAMIC_SCORE_COVERAGE_BELOW_MINIMUM")
    if realtime_coverage < DYNAMIC_MARKET_MIN_SCORE_COVERAGE:
        reason_codes.append("DYNAMIC_REALTIME_COVERAGE_BELOW_MINIMUM")
    return {
        "status": "degraded" if reason_codes else "healthy",
        "reason_codes": list(dict.fromkeys(reason_codes)),
        "warning_codes": warning_codes,
        "universe_origin": origin or None,
        "target_count": target,
        "selected_count": selected,
        "eligible_discovery_count": eligible,
        "min_eligible_discovery_count": minimum,
        "raw_discovery_count": raw,
        "source_time_count": source_time_count,
        "source_fresh_count": source_fresh_count,
        "source_fresh_coverage": source_fresh_coverage,
        "source_expected_session": coverage.get("discovery_expected_session"),
        "quote_count": quote_count,
        "quote_coverage": quote_coverage,
        "realtime_count": realtime_count,
        "realtime_coverage": realtime_coverage,
        "deep_scored_count": max(0, int(scored_count)),
        "deep_score_coverage": score_coverage,
        "min_score_coverage": DYNAMIC_MARKET_MIN_SCORE_COVERAGE,
    }


def make_decision(candidates: list[dict], market: dict, pool_health: dict | None = None) -> dict:
    legacy_order = list(candidates)
    pool_health = pool_health or {"status": "healthy", "reason_codes": []}
    if pool_health.get("status") == "degraded":
        return {
            "action": "NO_TRADE",
            "title": "数据降级，暂停推荐",
            "message": "A股候选池或行情覆盖不足；保留候选研究结果，但不生成可执行推荐。",
            "primary": None,
            "blocked_candidate": legacy_order[0] if legacy_order else None,
            "watchlist": legacy_order[:8],
            "data_state": "DEGRADED",
            "blocker_codes": ["POOL_COVERAGE_INSUFFICIENT"],
        }
    if not legacy_order:
        return {
            "action": "NO_TRADE",
            "title": "无推荐",
            "message": "没有足够强的候选池，未来2周暂不推荐。",
            "primary": None,
            "watchlist": [],
            "data_state": "DEGRADED",
            "blocker_codes": ["NO_CANDIDATES"],
        }
    executable = [candidate for candidate in legacy_order if candidate_is_executable(candidate)]
    if not executable:
        return {
            "action": "NO_TRADE",
            "title": "无推荐",
            "message": "候选股均被客观行情、K线完整性或可交易性门控拦截。",
            "primary": None,
            "blocked_candidate": legacy_order[0],
            "watchlist": legacy_order[:8],
            "data_state": "DEGRADED",
            "blocker_codes": ["OBJECTIVE_GATE_BLOCKED"],
        }
    primary = executable[0]
    blockers: list[str] = []
    blocker_codes: list[str] = []
    if market.get("risk") == "high":
        blockers.append("指数环境触发高风险拦截")
        blocker_codes.append("MARKET_RISK_HIGH")
    if primary["confidence"] < 64:
        blockers.append("推荐度低于 64")
        blocker_codes.append("CONFIDENCE_BELOW_THRESHOLD")
    if primary.get("hard_risk_count", 0) >= 2:
        blockers.append("硬风险项过多，不适合未来2周持有")
        blocker_codes.append("HARD_RISK_COUNT")
    if len(primary["risk_flags"]) >= 3:
        blockers.append("候选股风险标签过多")
        blocker_codes.append("RISK_FLAGS_EXCESSIVE")
    if primary["amount_yi"] < 2.5:
        blockers.append("成交额不足，承接不够")
        blocker_codes.append("LIQUIDITY_INSUFFICIENT")
    if quote_near_limit_up(primary):
        blockers.append("信号日已接近涨停，次日追高性价比不足")
        blocker_codes.append("PRICE_NEAR_LIMIT_UP")
    if primary["estimated_2w_range"]["low_pct"] <= -5.5:
        blockers.append("预估下行空间过大")
        blocker_codes.append("DOWNSIDE_TOO_LARGE")

    if blockers:
        return {
            "action": "NO_TRADE",
            "title": "无推荐",
            "message": "；".join(blockers),
            "primary": None,
            "blocked_candidate": primary,
            "watchlist": legacy_order[:8],
            "data_state": "READY",
            "blocker_codes": blocker_codes,
        }
    return {
        "action": "BUY_CANDIDATE",
        "title": "两周推荐",
        "message": "满足实时买入价下未来2周上涨的买点纪律、资金承接和 UZI 风控阈值。",
        "primary": primary,
        "watchlist": _remaining_in_legacy_order(legacy_order, primary)[:8],
        "data_state": "READY",
        "blocker_codes": [],
    }


def _require_publication_pool(market: str, rows: list[dict], coverage: dict) -> None:
    """Fail inside the workflow retry loop before a short pool replaces latest.json."""
    target = {"a_share": A_SHARE_RECALL_TARGET, "hk": HK_RECALL_TARGET, "us": US_RECALL_TARGET}[market]
    if len(rows) == target:
        return
    diagnostic = {key: coverage[key] for key in (
        "discovery_attempts", "discovery_source", "discovery_completed_pages",
        "discovery_requested_pages", "eligible_discovery_size", "board_shortfalls", "route_shortfalls",
    ) if key in coverage}
    raise RuntimeError(
        f"{market.upper()} universe incomplete: {len(rows)}/{target}; "
        f"coverage={json.dumps(diagnostic, ensure_ascii=False)}"
    )


def run_selector(
    date_text: str | None = None, force: bool = False, *, for_publication: bool = False,
) -> dict:
    target_day = dt.date.fromisoformat(date_text) if date_text else default_target_date()
    signal_day = default_signal_date(target_day)
    generated_at = now_cn()
    run_slug = snapshot_slug(generated_at)
    cache_key = f"{target_day.isoformat()}_{signal_day.isoformat()}_{run_slug}.json"
    cache_path = PICKS / cache_key
    if not force:
        latest_path = PICKS / "latest.json"
        if latest_path.exists():
            cached = json.loads(latest_path.read_text(encoding="utf-8"))
            if cached.get("model_version") == MODEL_VERSION and cached.get("target_date") == target_day.isoformat():
                cached.setdefault("analysis_models", {})[
                    "historical_replay"
                ] = load_historical_replay_summary()
                return cached

    hot_date, event_rows = find_hot_pool(signal_day)
    broad_rows = load_broad_market_pool(limit=A_SHARE_RECALL_TARGET)
    broad_mode = "multi_route"
    if len(broad_rows) < A_SHARE_RECALL_TARGET:
        relaxed_rows = load_broad_market_pool(limit=A_SHARE_RECALL_TARGET, relaxed=True)
        broad_rows, _ = select_diversified_a_share_pool(
            merge_candidate_pools([], [*broad_rows, *relaxed_rows]),
            target=A_SHARE_RECALL_TARGET,
        )
        broad_mode = "multi_route_relaxed"
    # History is a recovery route, not a quota that displaces a healthy live
    # market row. It participates only when both live broad-source attempts
    # still leave the 300-name pool incomplete.
    cached_rows = (
        cached_a_share_pool(as_of=signal_day)
        if len(broad_rows) < A_SHARE_RECALL_TARGET
        else []
    )
    discovered_rows = merge_candidate_pools(event_rows, broad_rows + cached_rows)
    hot_rows, recall_coverage = select_diversified_a_share_pool(
        discovered_rows,
        target=A_SHARE_RECALL_TARGET,
    )
    if for_publication:
        _require_publication_pool("a_share", hot_rows, recall_coverage)
    market = index_quotes()
    industries = industry_heat()
    scored = score_candidates(hot_date, hot_rows, market)
    enrich_market_candidates(scored["candidates"], "a_share", market)
    quote_health = scored.get("quote_health") or quote_health_contract(len(hot_rows), 0, failed=True)
    pool_health = a_share_pool_health(
        broad_rows,
        event_count=len(event_rows),
        cached_count=len(cached_rows),
        quote_count=int(quote_health.get("quote_count") or 0),
        technical_attempted_count=int(scored.get("technical_attempted_size") or 0),
        technical_completed_count=int(scored.get("technical_kline_complete_size") or 0),
        deep_eligible_count=int(scored.get("deep_eligible_size") or 0),
        deep_attempted_count=int(scored.get("deep_attempted_size") or 0),
        deep_completed_count=int(scored.get("deep_scored_size") or 0),
        deep_score_limit=int(os.environ.get("CHAN_MAX_KLINE_CHECKS", str(A_SHARE_DEEP_SCORE_LIMIT))),
        merged_count=len(hot_rows),
        recall_coverage=recall_coverage,
    )
    decision = make_decision(scored["candidates"], market, pool_health=pool_health)
    # Do not reuse the pre-HK clock for later US observations. The run identity
    # remains generated_at; feature_cutoff_at below freezes completed evidence.
    hk_universe, hk_recall = load_dynamic_market_pool("hk")
    if for_publication:
        _require_publication_pool("hk", hk_universe, hk_recall)
    us_universe, us_recall = load_dynamic_market_pool("us")
    if for_publication:
        _require_publication_pool("us", us_universe, us_recall)
    hk_scored = score_serenity_candidates("hk", hk_universe)
    us_scored = score_serenity_candidates("us", us_universe)
    market_observation_cutoff = now_cn()
    hk_recall.update(_dynamic_source_time_coverage(hk_universe, "hk", as_of=market_observation_cutoff))
    us_recall.update(_dynamic_source_time_coverage(us_universe, "us", as_of=market_observation_cutoff))
    hk_market_context = market_context_from_benchmark("hk")
    us_market_context = market_context_from_benchmark("us")
    enrich_market_candidates(hk_scored["candidates"], "hk", hk_market_context)
    enrich_market_candidates(us_scored["candidates"], "us", us_market_context)
    empty_yahoo_health = {
        "status": "unavailable",
        "source": "Yahoo Finance 1m includePrePost + daily chart",
        "requested_count": 0,
        "quote_count": 0,
        "realtime_count": 0,
        "stale_realtime_count": 0,
        "stale_realtime_symbols": [],
        "quote_coverage": 0.0,
        "realtime_coverage": 0.0,
        "freshness_policy": YAHOO_QUOTE_FRESHNESS_POLICY,
        "reason_codes": ["QUOTE_INPUT_EMPTY"],
        "warning_codes": [],
    }
    hk_quote_health = hk_scored.get("quote_health") or {
        **empty_yahoo_health,
        "freshness_reference_session": expected_quote_session("hk", generated_at).isoformat(),
    }
    us_quote_health = us_scored.get("quote_health") or {
        **empty_yahoo_health,
        "freshness_reference_session": expected_quote_session("us", generated_at).isoformat(),
    }
    hk_pool_health = dynamic_market_pool_health(
        "hk",
        hk_recall,
        hk_quote_health,
        scored_count=hk_scored["scored_size"],
        as_of=market_observation_cutoff,
    )
    us_pool_health = dynamic_market_pool_health(
        "us",
        us_recall,
        us_quote_health,
        scored_count=us_scored["scored_size"],
        as_of=market_observation_cutoff,
    )
    hk_decision = make_serenity_decision(
        hk_scored["candidates"], "hk", quote_health=hk_quote_health, pool_health=hk_pool_health
    )
    us_decision = make_serenity_decision(
        us_scored["candidates"], "us", quote_health=us_quote_health, pool_health=us_pool_health
    )
    trade_windows = market_trade_windows(generated_at, horizon_sessions=FORECAST_TRADE_DAYS)
    forecast_end = max(
        dt.date.fromisoformat(window["forecast_end_trade_date"])
        for window in trade_windows.values()
    )
    market_sections = {
        "a_share": {
            "key": "a_share",
            "label": "A股",
            "description": "A股实时价 + UZI评审团/风控重权重 + CZSC结构 + Serenity AI 上游瓶颈。",
            "decision": decision,
            "_candidate_pool": scored.get("research_candidates", scored["candidates"]),
            "pool_health": pool_health,
            "quote_health": quote_health,
            "stats": {
                "raw_pool_size": scored["raw_pool_size"],
                "universe_size": scored["raw_pool_size"],
                "recall_target": A_SHARE_RECALL_TARGET,
                "recall_selected_size": len(hot_rows),
                "recall_shortfall": recall_coverage["shortfall_count"],
                "raw_discovery_size": len(event_rows) + len(broad_rows) + len(cached_rows),
                "deduped_discovery_size": len(discovered_rows),
                "board_targets": recall_coverage["board_targets"],
                "board_counts": recall_coverage["board_coverage"],
                "board_shortfalls": recall_coverage["board_shortfalls"],
                "route_targets": recall_coverage["route_targets"],
                "route_counts": recall_coverage["route_counts"],
                "route_hit_counts": recall_coverage["route_hit_counts"],
                "route_shortfalls": recall_coverage["route_shortfalls"],
                "recall_manifest": _a_share_recall_manifest(hot_rows),
                "source_counts": recall_source_counts(hot_rows, "a_share"),
                "recall_backfill_count": recall_coverage["backfill_count"],
                "deep_score_limit": int(os.environ.get("CHAN_MAX_KLINE_CHECKS", str(A_SHARE_DEEP_SCORE_LIMIT))),
                "deep_eligible_size": scored.get("deep_eligible_size", 0),
                "deep_attempted_size": scored.get("deep_attempted_size", 0),
                "event_pool_size": len(event_rows),
                "broad_pool_size": len(broad_rows),
                "cached_pool_size": len(cached_rows),
                "broad_pool_mode": broad_mode,
                "valid_quote_size": int(quote_health.get("quote_count") or 0),
                "base_scored_size": scored.get("base_scored_size", 0),
                "technical_attempted_size": scored.get("technical_attempted_size", 0),
                "technical_scored_size": scored.get("technical_scored_size", 0),
                "technical_kline_complete_size": scored.get("technical_kline_complete_size", 0),
                "technical_incomplete_size": max(
                    0,
                    int(scored.get("technical_attempted_size") or 0)
                    - int(scored.get("technical_kline_complete_size") or 0),
                ),
                "technical_kline_coverage": scored.get("technical_kline_coverage", 0.0),
                "deep_scored_size": scored.get("deep_scored_size", scored["scored_size"]),
                "deep_kline_coverage": scored.get("deep_kline_coverage", 0.0),
                "scored_size": scored["scored_size"],
                "dragon_count": scored["dragon_count"],
            },
        },
        "hk": {
            "key": "hk",
            "label": "港股",
            "description": "港股公开市场榜单动态召回 200 只，再以 Yahoo 行情、Chan/CZSC、Serenity 与 UZI 全量深评。",
            "decision": hk_decision,
            "_candidate_pool": hk_scored["candidates"],
            "pool_health": hk_pool_health,
            "quote_health": hk_quote_health,
            "market_context": hk_market_context,
            "stats": {
                **hk_recall,
                "raw_pool_size": hk_scored["raw_pool_size"],
                "universe_size": len(hk_universe),
                "recall_target": HK_RECALL_TARGET,
                "recall_selected_size": len(hk_universe),
                "recall_shortfall": max(0, HK_RECALL_TARGET - len(hk_universe)),
                "source_counts": hk_recall.get("source_counts") or recall_source_counts(hk_universe, "hk"),
                "event_pool_size": 0,
                "broad_pool_size": int(hk_recall.get("eligible_discovery_size") or 0),
                "valid_quote_size": int(hk_quote_health.get("quote_count") or 0),
                "deep_scored_size": hk_scored["scored_size"],
                "scored_size": hk_scored["scored_size"],
                "dragon_count": 0,
            },
        },
        "us": {
            "key": "us",
            "label": "美股",
            "description": "美股公开市场榜单动态召回 300 只，再以 Yahoo 行情、Chan/CZSC、Serenity 与 UZI 全量深评。",
            "decision": us_decision,
            "_candidate_pool": us_scored["candidates"],
            "pool_health": us_pool_health,
            "quote_health": us_quote_health,
            "market_context": us_market_context,
            "stats": {
                **us_recall,
                "raw_pool_size": us_scored["raw_pool_size"],
                "universe_size": len(us_universe),
                "recall_target": US_RECALL_TARGET,
                "recall_selected_size": len(us_universe),
                "recall_shortfall": max(0, US_RECALL_TARGET - len(us_universe)),
                "source_counts": us_recall.get("source_counts") or recall_source_counts(us_universe, "us"),
                "event_pool_size": 0,
                "broad_pool_size": int(us_recall.get("eligible_discovery_size") or 0),
                "valid_quote_size": int(us_quote_health.get("quote_count") or 0),
                "deep_scored_size": us_scored["scored_size"],
                "scored_size": us_scored["scored_size"],
                "dragon_count": 0,
            },
        },
    }
    result = {
        "model_version": MODEL_VERSION,
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "generated_label": generated_at.strftime("%Y-%m-%d %H:%M"),
        "automation": automation_metadata(),
        "snapshot_key": cache_key,
        "target_date": target_day.isoformat(),
        "next_trade_date": target_day.isoformat(),
        "forecast_end_date": forecast_end.isoformat(),
        "forecast_horizon": f"{FORECAST_TRADE_DAYS}个交易日 / 约2周",
        "signal_date": hot_date,
        "holding_plan": "按实时/盘前盘中盘后买入价进入未来2周观察窗口；若跌破止损线、MA20失守或推荐度显著下降，提前退出。",
        "decision": decision,
        "markets": market_sections,
        "market": market,
        "industry_heat": industries,
        "analysis_models": scored.get("analysis_models") or {
            "dual_low": {
                "model_id": DUAL_LOW_MODEL_ID,
                "package_version": DUAL_LOW_PACKAGE_VERSION,
                "mode": "shadow_overlay",
                "status": "unavailable",
                "reason_code": "MODEL_RESULT_MISSING",
                "supported_markets": ["a_share"],
                "pool_scope": DUAL_LOW_POOL_SCOPE,
                "participates_in_decision": False,
            }
        },
        "stats": {
            "hot_pool_size": scored["raw_pool_size"],
            "event_pool_size": len(event_rows),
            "broad_pool_size": len(broad_rows),
            "cached_pool_size": len(cached_rows),
            "broad_pool_mode": broad_mode,
            "scored_size": scored["scored_size"],
            "dragon_count": scored["dragon_count"],
        },
        "chan_rules": CHAN_RULES,
        "czsc_rules": CZSC_RULES,
        "uzi_rules": UZI_RULES,
        "serenity_rules": SERENITY_RULES,
        "live_quote_policy": {
            "objective": "以当前可成交参考价买入后，未来2周取得正收益；少赚可以，优先避免亏损。",
            "a_share": "腾讯财经实时行情；非交易时段保留最近行情并标注时段。",
            "hk_us": "Yahoo Finance 1分钟 includePrePost；美股尽量纳入盘前/盘中/盘后价格，港股按可得实时/收盘状态降级。",
        },
        "research_runtime": runtime_research_status(),
        "serenity_source": serenity_source_status(),
        "accuracy_note": (
            "推荐度是规则模型按实时买入价、两周趋势、产业链、CZSC结构、UZI评审团/风控和资金承接映射的先验估计；"
            "需要持续保存半小时快照后，用真实两周收益滚动校准。"
        ),
        "disclaimer": "本工具是量化决策辅助，不构成投资建议，不保证盈利。",
    }
    result["point_in_time_universe"] = build_point_in_time_universe(
        generated_at,
        hot_date,
        trade_windows,
        {"a_share": hot_rows, "hk": hk_universe, "us": us_universe},
        {
            "a_share": scored.get("research_candidates", scored["candidates"]),
            "hk": hk_scored["candidates"],
            "us": us_scored["candidates"],
        },
    )
    prepare_opportunity_evidence(result)
    run_id = str((result.get("automation") or {}).get("run_id") or "")
    if event_pipeline is not None:
        try:
            result["events"] = event_pipeline.collect_for_snapshot(
                result,
                run_id,
                now=generated_at,
            )
        except Exception as exc:
            result["events"] = {
                "generated_at": result.get("generated_at"),
                "pipeline": {
                    "contract_version": "official-event-pipeline-v1",
                    "run_id": run_id,
                    "status": "PARTIAL",
                    "scanned_at": generated_at.isoformat(timespec="seconds"),
                    "markets": [],
                    "markets_attempted": ["a_share", "hk", "us"],
                    "scanned_symbols": {"a_share": [], "hk": [], "us": []},
                    "source_manifest": [],
                    "reason_code": f"EVENT_PIPELINE_FAILED:{type(exc).__name__}",
                },
                "items": [],
                "stats": {"automatic_external": 0, "decision_eligible": 0},
            }
    # ``generated_at`` remains the scheduler/run identity.  This separate
    # cutoff freezes the last evidence timestamp visible to the prediction and
    # prevents a few seconds of legitimate in-run observations from being
    # rejected as forward data during later rank-sample joins.
    result["feature_cutoff_at"] = now_cn().isoformat(timespec="microseconds")
    result.setdefault("analysis_models", {})["ten_day_return"] = build_ten_day_shadow_model_contract(
        result,
        generated_at,
    )
    if ten_day_rank_model is not None and rank_sample_pipeline is not None:
        try:
            rank_samples, rank_diagnostics = rank_sample_pipeline.load_mature_rank_samples(
                OUTCOMES / "observations",
                OUTCOMES / "observation-settlements",
                PICKS,
                return_diagnostics=True,
            )
            rank_contract = ten_day_rank_model.fit_walk_forward(
                rank_samples,
                collection_diagnostics=rank_diagnostics,
            )
        except Exception as exc:
            rank_contract = ten_day_rank_model.build_collecting_contract(
                collection_diagnostics={
                    "error_type": type(exc).__name__,
                    "sample_count": 0,
                },
                additional_reason_codes=("POINT_IN_TIME_LEDGER_INVALID",),
            )
    else:
        rank_contract = {
            "model_id": "ten-day-excess-rank-shadow-v2",
            "status": "UNAVAILABLE",
            "calibrated": False,
            "costs_ready": False,
            "tail_risk_ready": False,
            "participates_in_decision": False,
            "production_eligible": False,
            "reason_codes": ["RANK_MODEL_MODULE_UNAVAILABLE"],
        }
    result["analysis_models"]["ten_day_excess_rank"] = rank_contract
    result["analysis_models"]["historical_replay"] = load_historical_replay_summary()
    result["rule_outcome_tracking"] = history_evaluation.evaluate_rule_outcome_performance(
        rule_outcome_ledger.load_rule_outcome_batches(OUTCOMES / "rule-settlements")
    )
    result = enrich_snapshot_v2(result)
    cache_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (PICKS / "latest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


class AppHandler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path: str) -> str:
        clean = urllib.parse.urlparse(path).path
        if clean == "/":
            return str(STATIC / "index.html")
        if clean.startswith("/static/"):
            return str(ROOT / clean.lstrip("/"))
        return str(STATIC / clean.lstrip("/"))

    def send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/pick":
            query = urllib.parse.parse_qs(parsed.query)
            snapshot_key = query.get("snapshot", [""])[0]
            if snapshot_key:
                snapshot = load_pick_snapshot(snapshot_key)
                if snapshot:
                    self.send_json(snapshot)
                    return
                self.send_json({"error": "未找到指定历史快照"}, 404)
                return
            date_text = query.get("date", [None])[0]
            force = query.get("force", ["0"])[0] == "1"
            try:
                self.send_json(run_selector(date_text=date_text, force=force))
            except Exception as exc:
                self.send_json({"error": str(exc), "disclaimer": "数据源暂不可用，请稍后重试。"}, 500)
            return
        if parsed.path == "/api/history":
            query = urllib.parse.parse_qs(parsed.query)
            limit = int(query.get("limit", ["30"])[0])
            view = query.get("view", ["daily"])[0]
            self.send_json(history_payload(limit=max(1, min(limit, 1000)), view=view))
            return
        if parsed.path == "/api/live":
            query = urllib.parse.parse_qs(parsed.query)
            market_key = query.get("market", ["a_share"])[0]
            code = query.get("code", [""])[0]
            try:
                self.send_json(live_stock_payload(market_key, code))
            except Exception as exc:
                self.send_json({"error": "实时行情暂不可用", "detail": str(exc)}, 502)
            return
        if parsed.path == "/api/latest-summary":
            latest = PICKS / "latest.json"
            if not latest.exists():
                self.send_json({"error": "暂无历史决策缓存"}, 404)
                return
            payload = json.loads(latest.read_text(encoding="utf-8"))
            self.send_json({"ok": True, "time": now_cn().isoformat(timespec="seconds"), "latest": summarize_pick(payload)})
            return
        if parsed.path == "/api/latest":
            latest = PICKS / "latest.json"
            if not latest.exists():
                self.send_json({"error": "暂无历史决策缓存"}, 404)
                return
            payload = json.loads(latest.read_text(encoding="utf-8"))
            self.send_json(payload)
            return
        if parsed.path == "/api/status":
            latest = PICKS / "latest.json"
            payload = {
                "ok": True,
                "time": now_cn().isoformat(timespec="seconds"),
                "has_latest": latest.exists(),
                "latest_path": str(latest) if latest.exists() else None,
            }
            self.send_json(payload)
            return
        super().do_GET()


def scheduler_loop() -> None:
    last_run = ""
    update_slots = {
        (8, 58),
        (9, 58),
        (10, 58),
        (12, 58),
        (13, 58),
        (14, 58),
        (21, 28),
        (23, 58),
    }
    while True:
        current = now_cn()
        key = current.strftime("%Y-%m-%d %H:%M")
        in_update_window = current.weekday() < 5 and (current.hour, current.minute) in update_slots
        if in_update_window and key != last_run:
            last_run = key
            try:
                run_selector(date_text=current.date().isoformat(), force=True)
            except Exception as exc:
                log_path = CACHE / "scheduler-error.log"
                log_path.write_text(f"{current.isoformat()} {exc}\n", encoding="utf-8")
        time.sleep(20)


class ReusableThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


def serve(port: int, host: str) -> None:
    threading.Thread(target=scheduler_loop, daemon=True).start()
    with ReusableThreadingTCPServer((host, port), AppHandler) as httpd:
        print(f"Smart stock selector running at http://{host}:{port}")
        httpd.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8790")))
    parser.add_argument("--once", action="store_true", help="Run selector once and print JSON.")
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="With --once, print only a compact run summary instead of the full snapshot.",
    )
    parser.add_argument("--date", help="Target date, YYYY-MM-DD.")
    parser.add_argument("--force", action="store_true", help="Ignore cache.")
    args = parser.parse_args()
    if args.once:
        snapshot = run_selector(
            args.date, force=args.force, for_publication=bool(os.environ.get("GENERATION_ATTEMPT"))
        )
        if args.quiet:
            print(
                json.dumps(
                    {
                        "snapshot_key": snapshot.get("snapshot_key"),
                        "target_date": snapshot.get("target_date"),
                        "generated_at": snapshot.get("generated_at"),
                        "global_action": (snapshot.get("global_decision") or {}).get("action"),
                        "ten_day_model_status": (
                            ((snapshot.get("analysis_models") or {}).get("ten_day_return") or {}).get("status")
                        ),
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        else:
            print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        return
    serve(args.port, args.host)


if __name__ == "__main__":
    main()
