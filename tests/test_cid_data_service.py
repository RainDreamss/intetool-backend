"""cid_data_service 归一化纯逻辑测试（零 mock、零网络，tests/unit 层首批用例）。

覆盖 CID v2.1.0 契约调研确认的关键坑：
- ID 字段 float64 退化（腾讯 int+null 共存）不得产出 "123.0"
- NaN / pd.NA / NaT 判空（pd.NA != pd.NA 返回 pd.NA，bool() 抛错的陷阱）
- 阿里 Tea to_map 省略 None 键 → 列漂移，缺键必须归一为 None
- tags 两种键名风格（key/Key）归一
- 时间多形态解析（ISO+Z / 偏移 / epoch 秒与毫秒 / 垃圾值）
"""
import math
from datetime import datetime

import pandas as pd
import pytest

from app.exceptions import ValidationError
from app.services import cid_data_service
from app.services.cid_data_service import (
    _aliyun_normalize_associations,
    _aliyun_normalize_rule,
    _aliyun_normalize_resource,
    _clean,
    _counts_df_to_rows,
    _id_str,
    _is_null,
    _normalize_tags,
    _parse_cloud_datetime,
    _to_bool,
    _volcengine_normalize_associations,
    _volcengine_normalize_rule,
    _volcengine_normalize_resource,
)


class TestIsNull:
    @pytest.mark.parametrize("v", [None, float('nan'), pd.NA, pd.NaT])
    def test_null_likes(self, v):
        assert _is_null(v) is True

    @pytest.mark.parametrize("v", [0, '', False, 1.5, 'x', [], {}])
    def test_non_null(self, v):
        assert _is_null(v) is False

    def test_containers_with_nan_inside_are_not_null(self):
        # pd.isna 对容器返回数组，bool 化抛错 → 必须视为非空而不是异常
        assert _is_null({'a': float('nan')}) is False
        assert _is_null([float('nan')]) is False


class TestIdStr:
    def test_float_degradation_loses_dot_zero(self):
        # 腾讯 int 列与 null 共存退化 float64：12345.0 必须归一为 "12345"
        assert _id_str(12345.0) == '12345'

    def test_nan_and_none(self):
        assert _id_str(float('nan')) is None
        assert _id_str(None) is None
        assert _id_str(pd.NA) is None

    def test_str_strip_and_empty(self):
        assert _id_str('  i-fake001 ') == 'i-fake001'
        assert _id_str('   ') is None

    def test_int_passthrough(self):
        assert _id_str(42) == '42'

    def test_non_float_number_untouched(self):
        assert _id_str(3.14) == '3.14'
        assert not math.isnan(3.14)


class TestClean:
    def test_nan_to_none(self):
        assert _clean(float('nan')) is None
        assert _clean(pd.NA) is None

    def test_values_passthrough(self):
        assert _clean('x') == 'x'
        assert _clean(0) == 0


class TestNormalizeTags:
    def test_lower_keys(self):
        assert _normalize_tags([{'key': 'env', 'value': 'prod'}]) == \
            [{'key': 'env', 'value': 'prod'}]

    def test_pascal_keys(self):
        assert _normalize_tags([{'Key': 'env', 'Value': 'prod'}]) == \
            [{'key': 'env', 'value': 'prod'}]

    def test_null_value_becomes_empty_str(self):
        assert _normalize_tags([{'Key': 'env', 'Value': None}]) == \
            [{'key': 'env', 'value': ''}]

    @pytest.mark.parametrize("raw", [None, float('nan'), pd.NA, 'not-a-list', 42])
    def test_junk_input_gives_empty_list(self, raw):
        assert _normalize_tags(raw) == []

    def test_items_without_key_skipped(self):
        assert _normalize_tags([{'Value': 'v'}, 'junk', {'key': 'k'}]) == \
            [{'key': 'k', 'value': ''}]


class TestParseCloudDatetime:
    def test_iso_with_z(self):
        assert _parse_cloud_datetime('2026-01-02T03:04:05Z') == datetime(2026, 1, 2, 3, 4, 5)

    def test_iso_with_offset_converted_to_utc(self):
        assert _parse_cloud_datetime('2026-01-02T11:04:05+08:00') == datetime(2026, 1, 2, 3, 4, 5)

    def test_space_separated(self):
        assert _parse_cloud_datetime('2026-01-02 03:04:05') == datetime(2026, 1, 2, 3, 4, 5)

    def test_epoch_seconds_and_millis(self):
        assert _parse_cloud_datetime(1767322800) == datetime(2026, 1, 2, 3, 0)
        assert _parse_cloud_datetime(1767322800000) == datetime(2026, 1, 2, 3, 0)

    @pytest.mark.parametrize("v", [None, float('nan'), '', 'not-a-date', '2026-13-45', object()])
    def test_unparsable_gives_none(self, v):
        assert _parse_cloud_datetime(v) is None


class TestAliyunNormalizeResource:
    def test_full_record(self):
        row = _aliyun_normalize_resource({
            'ResourceId': 'i-fake001',
            'ResourceName': 'web-01',
            'ResourceType': 'ACS::ECS::Instance',
            'RegionId': 'cn-hangzhou',
            'ZoneId': 'cn-hangzhou-a',
            'CreateTime': '2026-01-02T03:04:05Z',
            'Tags': [{'Key': 'env', 'Value': 'prod'}],
            'AccountId': '1234567890fake',
        })
        assert row['resource_id'] == 'i-fake001'
        assert row['resource_name'] == 'web-01'
        assert row['resource_type'] == 'ACS::ECS::Instance'
        assert row['region'] == 'cn-hangzhou'
        assert row['zone'] == 'cn-hangzhou-a'
        assert row['created_at_resource'] == datetime(2026, 1, 2, 3, 4, 5)
        assert row['tags'] == [{'key': 'env', 'value': 'prod'}]
        assert row['raw']['AccountId'] == '1234567890fake'   # 原文保留在 raw

    def test_missing_keys_become_none(self):
        # Tea to_map 省略 None 键 → 列漂移：任何键都可能不存在
        row = _aliyun_normalize_resource({'ResourceId': 'i-fake002'})
        assert row['resource_name'] is None
        assert row['region'] is None
        assert row['created_at_resource'] is None
        assert row['tags'] == []

    def test_nan_values_become_none(self):
        row = _aliyun_normalize_resource({
            'ResourceId': 'i-fake003',
            'ResourceName': float('nan'),
            'Tags': float('nan'),
        })
        assert row['resource_name'] is None
        assert row['tags'] == []


class TestCountsDfToRows:
    def test_normal_df(self):
        df = pd.DataFrame({'count': [3, 1], 'group_name': ['ACS::ECS::Instance', 'ACS::OSS::Bucket']})
        assert _counts_df_to_rows(df) == [
            {'group_name': 'ACS::ECS::Instance', 'count': 3},
            {'group_name': 'ACS::OSS::Bucket', 'count': 1},
        ]

    def test_nan_group_name_kept_as_none(self):
        # 腾讯客户端聚合 dropna=False：group_name 可能为 NaN 组
        df = pd.DataFrame({'count': [2], 'group_name': [float('nan')]})
        assert _counts_df_to_rows(df) == [{'group_name': None, 'count': 2}]

    @pytest.mark.parametrize("df", [None, pd.DataFrame()])
    def test_empty(self, df):
        assert _counts_df_to_rows(df) == []


class TestToBool:
    @pytest.mark.parametrize("v", [True, 1, 1.0, 'true', 'TRUE', 'enabled', 'on', 'yes'])
    def test_truthy(self, v):
        assert _to_bool(v) is True

    @pytest.mark.parametrize("v", [False, 0, 0.0, 'false', 'disabled', 'off', 'no'])
    def test_falsy(self, v):
        assert _to_bool(v) is False

    @pytest.mark.parametrize("v", [None, float('nan'), pd.NA, 'maybe', object()])
    def test_unrecognized_gives_none(self, v):
        assert _to_bool(v) is None


class TestAliyunNormalizeRule:
    def test_full_record(self):
        row = _aliyun_normalize_rule({
            'RuleId': 'rule-fake001',
            'RuleName': 'cpu-alert',
            'Namespace': 'acs_ecs_dashboard',
            'ProductCategory': 'ecs',
            'EnableState': True,
            'SourceType': 'METRIC',
            'SendOK': True,          # 键名大小写特殊（非 SendOk），只进 raw
        })
        assert row['alarm_id'] == 'rule-fake001'
        assert row['alarm_name'] == 'cpu-alert'
        assert row['namespace'] == 'acs_ecs_dashboard'
        assert row['product_category'] == 'ecs'
        assert row['enabled'] is True
        assert row['rule_type_raw'] == 'METRIC'
        assert row['regions'] == []          # 阿里规则无地域字段
        assert row['raw']['SendOK'] is True

    def test_missing_keys_become_none(self):
        row = _aliyun_normalize_rule({'RuleId': 'rule-fake002'})
        assert row['alarm_name'] is None
        assert row['namespace'] is None
        assert row['enabled'] is None
        assert row['rule_type_raw'] is None


class TestAliyunNormalizeAssociations:
    def _df(self, rows):
        return pd.DataFrame(rows)

    def test_scope_passthrough_and_all_row_kept(self):
        df = self._df([
            {'alarm_id': 'r1', 'resource_id': 'i-fake1', 'scope': 'INSTANCE',
             'Namespace': 'acs_ecs_dashboard'},
            {'alarm_id': 'r2', 'resource_id': None, 'scope': 'ALL',
             'Namespace': 'acs_rds_dashboard'},
        ])
        out = _aliyun_normalize_associations(df)
        assert len(out) == 2
        instance = next(r for r in out if r['scope'] == 'INSTANCE')
        assert instance['resource_id'] == 'i-fake1'
        assert instance['namespace'] == 'acs_ecs_dashboard'
        all_row = next(r for r in out if r['scope'] == 'ALL')
        assert all_row['resource_id'] is None       # ALL 行保留，resource_id NULL

    def test_nan_resource_id_and_scope(self):
        df = self._df([{'alarm_id': 'r1', 'resource_id': float('nan'),
                        'scope': float('nan'), 'Namespace': 'ns'}])
        out = _aliyun_normalize_associations(df)
        assert out[0]['resource_id'] is None
        assert out[0]['scope'] == 'PARSE_ERROR'     # scope 缺失归安全侧

    def test_dedup_same_triple(self):
        df = self._df([
            {'alarm_id': 'r1', 'resource_id': 'i-fake1', 'scope': 'INSTANCE'},
            {'alarm_id': 'r1', 'resource_id': 'i-fake1', 'scope': 'INSTANCE'},
        ])
        assert len(_aliyun_normalize_associations(df)) == 1

    def test_rows_without_alarm_id_skipped(self):
        df = self._df([{'alarm_id': float('nan'), 'resource_id': 'i-fake1',
                        'scope': 'INSTANCE'}])
        assert _aliyun_normalize_associations(df) == []

    def test_numeric_alarm_id_cast_to_str(self):
        df = self._df([{'alarm_id': 123.0, 'resource_id': 456.0, 'scope': 'INSTANCE'}])
        out = _aliyun_normalize_associations(df)
        assert out[0]['alarm_id'] == '123'          # float64 退化不得产出 "123.0"
        assert out[0]['resource_id'] == '456'

    @pytest.mark.parametrize("df", [None, pd.DataFrame()])
    def test_empty(self, df):
        assert _aliyun_normalize_associations(df) == []


class TestVolcengineNormalizeResource:
    def test_full_record(self):
        row = _volcengine_normalize_resource({
            'resource_id': 'i-fakevolc01',
            'resource_name': 'volc-web-01',
            'service': 'ecs',
            'resource_type': 'Instance',
            'region': 'cn-beijing',
            'create_time': '2026-01-02T03:04:05Z',
            'tags': [{'key': 'env', 'value': 'prod'}],
            'account_id': '2100000000fake',
            'private_ip_address': '192.0.2.10',
        })
        assert row['resource_id'] == 'i-fakevolc01'
        assert row['resource_name'] == 'volc-web-01'
        assert row['resource_type'] == 'ecs.Instance'       # service.resource_type
        assert row['region'] == 'cn-beijing'
        assert row['zone'] is None
        assert row['status_native'] is None
        assert row['created_at_resource'] == datetime(2026, 1, 2, 3, 4, 5)
        assert row['tags'] == [{'key': 'env', 'value': 'prod'}]
        # account_id / IP 等只进 raw，不外显
        assert row['raw']['account_id'] == '2100000000fake'
        assert 'account_id' not in {k for k in row if k != 'raw'}

    def test_service_missing_falls_back_to_bare_type(self):
        row = _volcengine_normalize_resource({'resource_id': 'r1', 'resource_type': 'Instance'})
        assert row['resource_type'] == 'Instance'

    def test_both_service_and_type_missing_gives_none(self):
        row = _volcengine_normalize_resource({'resource_id': 'r1'})
        assert row['resource_type'] is None
        assert row['region'] is None
        assert row['created_at_resource'] is None
        assert row['tags'] == []

    def test_nan_values_become_none(self):
        row = _volcengine_normalize_resource({
            'resource_id': 'r1', 'resource_name': float('nan'),
            'service': float('nan'), 'resource_type': 'Instance',
            'tags': float('nan'),
        })
        assert row['resource_name'] is None
        assert row['resource_type'] == 'Instance'
        assert row['tags'] == []


class TestVolcengineNormalizeRule:
    def test_full_record(self):
        row = _volcengine_normalize_rule({
            'id': 12345,
            'rule_name': 'fake-cpu-rule',
            'namespace': 'VCM_ECS',
            'enable_state': 'Enabled',
            'rule_type': 'STATIC',
            'regions': ['cn-beijing', 'cn-shanghai'],
            'original_dimensions': {'ResourceID': ['i-fake1']},   # 只进 raw
        })
        assert row['alarm_id'] == '12345'          # int id → str
        assert row['alarm_name'] == 'fake-cpu-rule'
        assert row['namespace'] == 'VCM_ECS'
        assert row['product_category'] is None
        assert row['enabled'] is True
        assert row['rule_type_raw'] == 'STATIC'
        assert row['regions'] == ['cn-beijing', 'cn-shanghai']
        assert row['raw']['original_dimensions'] == {'ResourceID': ['i-fake1']}

    @pytest.mark.parametrize("state,expected", [
        ('Enabled', True), ('Disabled', False), (True, True), (False, False),
        ('unknown-state', None), (None, None),
    ])
    def test_enable_state_forms(self, state, expected):
        row = _volcengine_normalize_rule({'id': 1, 'enable_state': state})
        assert row['enabled'] is expected

    def test_regions_cast_and_drop_nulls(self):
        row = _volcengine_normalize_rule({'id': 1, 'regions': [123, None, 'cn-beijing']})
        assert row['regions'] == ['123', 'cn-beijing']

    def test_regions_missing_or_junk_gives_empty_list(self):
        assert _volcengine_normalize_rule({'id': 1})['regions'] == []
        assert _volcengine_normalize_rule({'id': 1, 'regions': float('nan')})['regions'] == []

    def test_missing_id_gives_none(self):
        row = _volcengine_normalize_rule({'rule_name': 'x'})
        assert row['alarm_id'] is None


class TestVolcengineNormalizeAssociations:
    def _df(self, rows):
        return pd.DataFrame(rows)

    def test_resource_id_non_null_maps_instance(self):
        df = self._df([{'id': 1001, 'resource_id': 'i-fake1', 'namespace': 'VCM_ECS'}])
        out = _volcengine_normalize_associations(df)
        assert len(out) == 1
        assert out[0]['alarm_id'] == '1001'
        assert out[0]['resource_id'] == 'i-fake1'
        assert out[0]['scope'] == 'INSTANCE'
        assert out[0]['namespace'] == 'VCM_ECS'
        assert out[0]['raw'] is None

    def test_nan_resource_id_maps_global_dimension(self):
        df = self._df([{'id': 1001, 'resource_id': float('nan'), 'namespace': 'VCM_ECS'}])
        out = _volcengine_normalize_associations(df)
        assert out[0]['scope'] == 'GLOBAL_DIMENSION'
        assert out[0]['resource_id'] is None

    def test_dedup_same_triple(self):
        df = self._df([
            {'id': 1, 'resource_id': 'i-fake1', 'namespace': 'ns'},
            {'id': 1, 'resource_id': 'i-fake1', 'namespace': 'ns'},
        ])
        assert len(_volcengine_normalize_associations(df)) == 1

    def test_alarm_id_column_takes_precedence_over_id(self):
        df = self._df([{'alarm_id': 'rule-999', 'id': 1001, 'resource_id': 'i-fake1'}])
        out = _volcengine_normalize_associations(df)
        assert out[0]['alarm_id'] == 'rule-999'

    def test_nan_alarm_id_falls_back_to_id(self):
        df = self._df([{'alarm_id': float('nan'), 'id': 1001, 'resource_id': 'i-fake1'}])
        assert _volcengine_normalize_associations(df)[0]['alarm_id'] == '1001'

    def test_rows_without_any_alarm_id_skipped(self):
        df = self._df([{'alarm_id': float('nan'), 'id': float('nan'),
                        'resource_id': 'i-fake1'}])
        assert _volcengine_normalize_associations(df) == []

    def test_numeric_ids_cast_to_str(self):
        df = self._df([{'id': 123.0, 'resource_id': 456.0}])
        out = _volcengine_normalize_associations(df)
        assert out[0]['alarm_id'] == '123'      # float64 退化不得产出 "123.0"
        assert out[0]['resource_id'] == '456'

    @pytest.mark.parametrize("df", [None, pd.DataFrame()])
    def test_empty(self, df):
        assert _volcengine_normalize_associations(df) == []


class TestProviderDispatch:
    def test_resource_inventory_volcengine(self, monkeypatch):
        sentinel = {'by_type': [], 'by_region': [], 'expected_total': None, 'rows': []}
        monkeypatch.setattr(cid_data_service, 'fetch_volcengine_resource_inventory',
                            lambda ak, sk, **kwargs: sentinel)
        assert cid_data_service.fetch_resource_inventory(
            'volcengine', 'fake-ak', 'fake-sk', page_size=100) is sentinel

    def test_alarm_data_volcengine(self, monkeypatch):
        sentinel = {'rules': [], 'associations': []}
        monkeypatch.setattr(cid_data_service, 'fetch_volcengine_alarm_data',
                            lambda ak, sk, **kwargs: sentinel)
        assert cid_data_service.fetch_alarm_data(
            'volcengine', 'fake-ak', 'fake-sk', page_size=100) is sentinel

    def test_unsupported_provider_still_rejected(self):
        with pytest.raises(ValidationError):
            cid_data_service.fetch_resource_inventory('tencentcloud', 'ak', 'sk')
