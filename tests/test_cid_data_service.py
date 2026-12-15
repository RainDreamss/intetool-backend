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
    _tencentcloud_local_counts,
    _tencentcloud_normalize_associations,
    _tencentcloud_normalize_resource,
    _tencentcloud_normalize_rule,
    _to_bool,
    _volcengine_normalize_associations,
    _volcengine_normalize_rule,
    _volcengine_normalize_resource,
    fetch_tencentcloud_resource_inventory,
    fetch_volcengine_resource_inventory,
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


class TestVolcengineResourceInventoryDisambiguation:
    """火山明细 resource_id 消歧（Kafka.allowlist / iam.project 的 "default"）。"""

    @staticmethod
    def _patch_client(monkeypatch, records, counts=None):
        """替换 CID 火山 Resource 客户端，隔离网络；counts 独立于明细行数。"""
        # 火山包 __init__ 以同名类覆盖了 Resource 属性，点号 import as 会拿到类，
        # 必须走 importlib 取真正的子模块。
        import importlib
        resource_mod = importlib.import_module(
            'cloudinstancehandler.volcengine.Resource')

        total = len(records) if counts is None else counts

        class FakeResource:
            def __init__(self, ak, sk):
                pass

            async def fetch_resource_counts(self, group_by_key=None):
                return pd.DataFrame([{'group_name': 'fake-group', 'count': total}])

            async def fetch_instance_info(self, page_size=100, sleep_time=2):
                return records

        monkeypatch.setattr(resource_mod, 'Resource', FakeResource)

    def test_duplicate_default_ids_synthesized_unique_ids_untouched(self, monkeypatch):
        allowlist_regions = [
            'ap-southeast-1', 'ap-southeast-3', 'cn-beijing',
            'cn-guangzhou', 'cn-hongkong', 'cn-shanghai',
        ]
        records = [
            {'resource_id': 'default', 'resource_name': f'kafka-allowlist-{region}',
             'service': 'Kafka', 'resource_type': 'allowlist', 'region': region}
            for region in allowlist_regions
        ] + [
            {'resource_id': 'default', 'resource_name': 'default-project',
             'service': 'iam', 'resource_type': 'project', 'region': 'global'},
            {'resource_id': 'i-fakevolc01', 'resource_name': 'volc-web-01',
             'service': 'ecs', 'resource_type': 'Instance', 'region': 'cn-beijing'},
            {'resource_id': 'vke-fakecluster01', 'resource_name': 'fake-cluster',
             'service': 'vke', 'resource_type': 'Cluster', 'region': 'cn-shanghai'},
            {'resource_id': 'vpc-fake01', 'resource_name': 'fake-vpc',
             'service': 'vpc', 'resource_type': 'VPC', 'region': 'cn-guangzhou'},
        ]
        self._patch_client(monkeypatch, records)

        result = fetch_volcengine_resource_inventory('fake-ak', 'fake-sk')
        rows = result['rows']

        # 7 个重复 id + 3 个唯一 id → 输出仍为 10 行，且全部唯一
        assert len(rows) == 10
        ids = [row['resource_id'] for row in rows]
        assert len(set(ids)) == 10

        # 唯一 id 原样保留（扫描覆盖判定依赖原生 id）
        assert {'i-fakevolc01', 'vke-fakecluster01', 'vpc-fake01'} <= set(ids)

        # 7 个 "default" 行合成为 原生id@资源类型@地域，互不相同
        synthesized = {rid for rid in ids if rid.startswith('default@')}
        expected = {
            f'default@Kafka.allowlist@{region}' for region in allowlist_regions
        } | {'default@iam.project@global'}
        assert synthesized == expected
        assert all(rid.count('@') == 2 for rid in synthesized)

        # raw 保留云端原始记录，原生 resource_id 仍为 "default"
        for row in rows:
            if row['resource_id'].startswith('default@'):
                assert row['raw']['resource_id'] == 'default'

        # counts 独立：expected_total 来自云端概览，不受消歧影响
        assert result['expected_total'] == 10

    def test_true_duplicate_rows_keep_first_only(self, monkeypatch):
        # 同 id 同类型同地域的两行合成后完全相同：保留第一条、丢弃后续
        records = [
            {'resource_id': 'default', 'resource_name': 'kafka-allowlist-a',
             'service': 'Kafka', 'resource_type': 'allowlist', 'region': 'cn-beijing'},
            {'resource_id': 'default', 'resource_name': 'kafka-allowlist-b',
             'service': 'Kafka', 'resource_type': 'allowlist', 'region': 'cn-beijing'},
        ]
        self._patch_client(monkeypatch, records, counts=2)

        result = fetch_volcengine_resource_inventory('fake-ak', 'fake-sk')
        assert len(result['rows']) == 1
        assert result['rows'][0]['resource_id'] == 'default@Kafka.allowlist@cn-beijing'
        assert result['rows'][0]['resource_name'] == 'kafka-allowlist-a'
        # counts 不受消歧影响：expected_total 仍是云端概览的 2
        assert result['expected_total'] == 2

    def test_unique_default_id_kept_native(self, monkeypatch):
        # 只出现 1 次的 id 即使值特殊也保持原生（唯一性由云端保证）
        records = [{
            'resource_id': 'default', 'resource_name': 'only-one',
            'service': 'Kafka', 'resource_type': 'allowlist', 'region': 'cn-beijing',
        }]
        self._patch_client(monkeypatch, records)

        result = fetch_volcengine_resource_inventory('fake-ak', 'fake-sk')
        assert [row['resource_id'] for row in result['rows']] == ['default']

    def test_missing_type_and_region_use_empty_segments(self, monkeypatch):
        # resource_type / region 为 None 时用空串占位，拼接格式固定
        records = [
            {'resource_id': 'default'},
            {'resource_id': 'default', 'service': 'iam', 'resource_type': 'project',
             'region': 'global'},
        ]
        self._patch_client(monkeypatch, records)

        ids = [row['resource_id']
               for row in fetch_volcengine_resource_inventory('fake-ak', 'fake-sk')['rows']]
        assert ids == ['default@@', 'default@iam.project@global']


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


class TestTencentcloudNormalizeResource:
    def test_full_record(self):
        row = _tencentcloud_normalize_resource({
            'ResourceId': 'ins-fake001',
            'ResourceAlias': 'tc-web-01',            # 腾讯无 ResourceName
            'ResourceType': 'qcs::cvm::instance',
            'RegionCode': 'ap-guangzhou',
            'ZoneCode': 'ap-guangzhou-3',
            'CreateTime': '2026-01-02T03:04:05Z',
            'Tags': [{'Key': 'env', 'Value': 'prod'}],
            'Uin': '1000000000fake',
        })
        assert row['resource_id'] == 'ins-fake001'
        assert row['resource_name'] == 'tc-web-01'
        assert row['resource_type'] == 'qcs::cvm::instance'
        assert row['region'] == 'ap-guangzhou'
        assert row['zone'] == 'ap-guangzhou-3'
        assert row['status_native'] is None
        assert row['created_at_resource'] == datetime(2026, 1, 2, 3, 4, 5)
        assert row['tags'] == [{'key': 'env', 'value': 'prod'}]
        # Uin 只进 raw，不外显
        assert row['raw']['Uin'] == '1000000000fake'
        assert 'Uin' not in {k for k in row if k != 'raw'}

    def test_missing_keys_become_none(self):
        row = _tencentcloud_normalize_resource({'ResourceId': 'ins-fake002'})
        assert row['resource_name'] is None
        assert row['resource_type'] is None
        assert row['region'] is None
        assert row['zone'] is None
        assert row['created_at_resource'] is None
        assert row['tags'] == []

    def test_nan_values_become_none(self):
        row = _tencentcloud_normalize_resource({
            'ResourceId': 'ins-fake003', 'ResourceAlias': float('nan'),
            'Tags': float('nan'),
        })
        assert row['resource_name'] is None
        assert row['tags'] == []


class TestTencentcloudLocalCounts:
    def test_counts_and_desc_order(self):
        rows = [
            {'resource_type': 'qcs::cvm::instance'},
            {'resource_type': 'qcs::cvm::instance'},
            {'resource_type': 'qcs::vpc::vpc'},
        ]
        assert _tencentcloud_local_counts(rows, 'resource_type') == [
            {'group_name': 'qcs::cvm::instance', 'count': 2},
            {'group_name': 'qcs::vpc::vpc', 'count': 1},
        ]

    def test_none_keys_skipped(self):
        rows = [{'region': 'ap-guangzhou'}, {'region': None}, {}]
        assert _tencentcloud_local_counts(rows, 'region') == [
            {'group_name': 'ap-guangzhou', 'count': 1}]

    def test_empty_rows(self):
        assert _tencentcloud_local_counts([], 'resource_type') == []

    def test_inventory_expected_total_none_and_local_aggregation(self, monkeypatch):
        # cloudrc 无服务端计数：概数是明细本地聚合，expected_total 恒 None
        import cloudinstancehandler.tencentcloud.Resource as resource_mod

        class FakeResource:
            def __init__(self, ak, sk):
                pass

            async def fetch_instance_info(self, **kwargs):
                return [
                    {'ResourceId': 'ins-fake1', 'ResourceType': 'qcs::cvm::instance',
                     'RegionCode': 'ap-guangzhou'},
                    {'ResourceId': 'ins-fake2', 'ResourceType': 'qcs::cvm::instance',
                     'RegionCode': 'ap-shanghai'},
                    {'ResourceId': 'vpc-fake1', 'ResourceType': 'qcs::vpc::vpc',
                     'RegionCode': 'ap-guangzhou'},
                    {'ResourceId': None, 'ResourceType': 'qcs::cvm::instance'},  # 脏行
                ]

        monkeypatch.setattr(resource_mod, 'Resource', FakeResource)
        result = fetch_tencentcloud_resource_inventory('fake-ak', 'fake-sk')
        assert result['expected_total'] is None
        assert len(result['rows']) == 3
        assert result['by_type'] == [
            {'group_name': 'qcs::cvm::instance', 'count': 2},
            {'group_name': 'qcs::vpc::vpc', 'count': 1},
        ]
        assert result['by_region'] == [
            {'group_name': 'ap-guangzhou', 'count': 2},
            {'group_name': 'ap-shanghai', 'count': 1},
        ]


class TestTencentcloudNormalizeRule:
    def test_full_record(self):
        row = _tencentcloud_normalize_rule({
            'PolicyId': 12345,
            'PolicyName': 'fake-cpu-policy',
            'Namespace': 'QCE.CVM',
            'MonitorType': 'MT_QCE',
            'Enable': 1,
            'Region': ['ap-guangzhou', 'ap-shanghai'],
            'UseSum': 0,                       # 只进 raw
        })
        assert row['alarm_id'] == '12345'
        assert row['alarm_name'] == 'fake-cpu-policy'
        assert row['namespace'] == 'QCE.CVM'
        assert row['product_category'] is None
        assert row['enabled'] is True
        assert row['rule_type_raw'] == 'MT_QCE'
        assert row['regions'] == ['ap-guangzhou', 'ap-shanghai']
        assert row['raw']['UseSum'] == 0

    def test_float64_policy_id_and_enable(self):
        # pandas 把 int 列退化为 float64：12345.0 → "12345"，1.0/0.0 → True/False
        row = _tencentcloud_normalize_rule({'PolicyId': 12345.0, 'Enable': 0.0})
        assert row['alarm_id'] == '12345'
        assert row['enabled'] is False
        assert _tencentcloud_normalize_rule(
            {'PolicyId': 1.0, 'Enable': 1.0})['enabled'] is True

    def test_region_missing_or_junk_gives_empty_list(self):
        assert _tencentcloud_normalize_rule({'PolicyId': 1})['regions'] == []
        assert _tencentcloud_normalize_rule(
            {'PolicyId': 1, 'Region': float('nan')})['regions'] == []

    def test_region_items_cast_and_drop_nulls(self):
        row = _tencentcloud_normalize_rule({'PolicyId': 1, 'Region': [123, None, 'ap-guangzhou']})
        assert row['regions'] == ['123', 'ap-guangzhou']

    def test_missing_id_gives_none(self):
        assert _tencentcloud_normalize_rule({'PolicyName': 'x'})['alarm_id'] is None


class TestTencentcloudNormalizeAssociations:
    def _df(self, rows):
        return pd.DataFrame(rows)

    def test_five_scopes_and_dual_region_rename(self):
        # 大写 Region（策略数组）与小写 region（绑定地域）同表两列，各归各位
        df = self._df([
            {'alarm_id': 1001, 'resource_id': 'ins-fake1', 'scope': 'INSTANCE',
             'Namespace': 'QCE.CVM', 'region': 'ap-guangzhou',
             'Region': ['ap-guangzhou', 'ap-shanghai']},
            {'alarm_id': 1001, 'resource_id': None, 'scope': 'ALL',
             'Namespace': 'QCE.CVM', 'region': None,
             'Region': ['ap-guangzhou']},
            {'alarm_id': 1002, 'resource_id': None, 'scope': 'TAG',
             'Namespace': 'QCE.CVM', 'tag_key': 'env', 'tag_value': 'prod',
             'region': None, 'Region': ['ap-guangzhou']},
            {'alarm_id': 1003, 'resource_id': None, 'scope': 'GROUP',
             'Namespace': 'QCE.CVM', 'instance_group_id': 'group-fake1',
             'region': None, 'Region': []},
            {'alarm_id': 1004, 'resource_id': None, 'scope': 'PARSE_ERROR',
             'Namespace': 'QCE.CVM', 'region': 'ap-shanghai', 'Region': []},
        ])
        out = _tencentcloud_normalize_associations(df)
        by_scope = {r['scope']: r for r in out}
        assert set(by_scope) == {'INSTANCE', 'ALL', 'TAG', 'GROUP', 'PARSE_ERROR'}
        assert by_scope['INSTANCE']['resource_id'] == 'ins-fake1'
        assert by_scope['INSTANCE']['object_region'] == 'ap-guangzhou'
        assert by_scope['INSTANCE']['policy_regions'] == ['ap-guangzhou', 'ap-shanghai']
        assert by_scope['ALL']['resource_id'] is None
        assert by_scope['ALL']['object_region'] is None
        assert by_scope['ALL']['policy_regions'] == ['ap-guangzhou']
        assert by_scope['TAG']['tag_key'] == 'env'
        assert by_scope['TAG']['tag_value'] == 'prod'
        assert by_scope['GROUP']['instance_group_id'] == 'group-fake1'
        assert by_scope['PARSE_ERROR']['object_region'] == 'ap-shanghai'

    def test_multi_tag_rows_not_merged(self):
        # TAG 多标签展开为多行 (alarm_id, None, 'TAG')：三元组去重会误并
        df = self._df([
            {'alarm_id': 1002, 'resource_id': None, 'scope': 'TAG',
             'tag_key': 'env', 'tag_value': 'prod'},
            {'alarm_id': 1002, 'resource_id': None, 'scope': 'TAG',
             'tag_key': 'team', 'tag_value': 'ops'},
        ])
        out = _tencentcloud_normalize_associations(df)
        assert len(out) == 2
        assert {(r['tag_key'], r['tag_value']) for r in out} == \
            {('env', 'prod'), ('team', 'ops')}

    def test_dedup_exact_same_row(self):
        df = self._df([
            {'alarm_id': 1001, 'resource_id': 'ins-fake1', 'scope': 'INSTANCE',
             'region': 'ap-guangzhou'},
            {'alarm_id': 1001, 'resource_id': 'ins-fake1', 'scope': 'INSTANCE',
             'region': 'ap-guangzhou'},
        ])
        out = _tencentcloud_normalize_associations(df)
        assert len(out) == 1

    def test_raw_whitelist_and_nan_exclusion(self):
        df = self._df([{
            'alarm_id': 1001, 'resource_id': None, 'scope': 'ALL',
            'PolicyId': 1001, 'PolicyName': 'fake-policy', 'Namespace': 'QCE.CVM',
            'IsDefault': 1, 'IsBindAll': 1, 'UseSum': 0,
            'InstanceGroupName': float('nan'),
            'UpdateTime': '2026-01-02 03:04:05',
            'MonitorType': 'MT_QCE', 'Enable': 1.0,
            'TagInstances': [{'Key': 'env'}],          # 不在白名单
        }])
        raw = _tencentcloud_normalize_associations(df)[0]['raw']
        assert raw['IsDefault'] == 1
        assert raw['IsBindAll'] == 1
        assert raw['PolicyName'] == 'fake-policy'
        assert raw['Enable'] == 1.0
        assert 'InstanceGroupName' not in raw          # NaN 不进 raw
        assert 'PolicyId' not in raw
        assert 'TagInstances' not in raw

    def test_raw_none_when_whitelist_all_empty(self):
        df = self._df([{'alarm_id': 1, 'resource_id': None, 'scope': 'ALL'}])
        assert _tencentcloud_normalize_associations(df)[0]['raw'] is None

    def test_missing_scope_maps_parse_error(self):
        df = self._df([{'alarm_id': 1, 'resource_id': None, 'scope': float('nan')}])
        assert _tencentcloud_normalize_associations(df)[0]['scope'] == 'PARSE_ERROR'

    def test_rows_without_alarm_id_skipped(self):
        df = self._df([{'alarm_id': float('nan'), 'resource_id': 'ins-fake1',
                        'scope': 'INSTANCE'}])
        assert _tencentcloud_normalize_associations(df) == []

    def test_non_list_region_column_gives_none(self):
        df = self._df([{'alarm_id': 1, 'resource_id': None, 'scope': 'ALL',
                        'Region': float('nan')}])
        assert _tencentcloud_normalize_associations(df)[0]['policy_regions'] is None

    @pytest.mark.parametrize("df", [None, pd.DataFrame()])
    def test_empty(self, df):
        assert _tencentcloud_normalize_associations(df) == []


class TestProviderDispatch:
    def test_resource_inventory_volcengine(self, monkeypatch):
        sentinel = {'by_type': [], 'by_region': [], 'expected_total': None, 'rows': []}
        monkeypatch.setattr(cid_data_service, 'fetch_volcengine_resource_inventory',
                            lambda ak, sk, **kwargs: sentinel)
        assert cid_data_service.fetch_resource_inventory(
            'volcengine', 'fake-ak', 'fake-sk', page_size=100) is sentinel

    def test_resource_inventory_tencentcloud(self, monkeypatch):
        sentinel = {'by_type': [], 'by_region': [], 'expected_total': None, 'rows': []}
        monkeypatch.setattr(cid_data_service, 'fetch_tencentcloud_resource_inventory',
                            lambda ak, sk, **kwargs: sentinel)
        assert cid_data_service.fetch_resource_inventory(
            'tencentcloud', 'fake-ak', 'fake-sk', page_size=100) is sentinel

    def test_alarm_data_volcengine(self, monkeypatch):
        sentinel = {'rules': [], 'associations': []}
        monkeypatch.setattr(cid_data_service, 'fetch_volcengine_alarm_data',
                            lambda ak, sk, **kwargs: sentinel)
        assert cid_data_service.fetch_alarm_data(
            'volcengine', 'fake-ak', 'fake-sk', page_size=100) is sentinel

    def test_alarm_data_tencentcloud(self, monkeypatch):
        sentinel = {'rules': [], 'associations': []}
        monkeypatch.setattr(cid_data_service, 'fetch_tencentcloud_alarm_data',
                            lambda ak, sk, **kwargs: sentinel)
        assert cid_data_service.fetch_alarm_data(
            'tencentcloud', 'fake-ak', 'fake-sk', page_size=100) is sentinel

    def test_unsupported_provider_still_rejected(self):
        # 华为顺延下期：两个入口仍抛 ValidationError
        with pytest.raises(ValidationError):
            cid_data_service.fetch_resource_inventory('huaweicloud', 'ak', 'sk')
        with pytest.raises(ValidationError):
            cid_data_service.fetch_alarm_data('huaweicloud', 'ak', 'sk')
