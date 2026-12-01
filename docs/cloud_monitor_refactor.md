# 云监控服务重构说明

## 背景
原 `cloud_monitor_service.py` 是临时实现，未遵循项目分层规范（models -> dao -> service -> schemas -> router）。
校验逻辑直接写在 service 层不合理。

## 重构目标
1. ✅ 统一阿里云和华为云返回的数据结构
2. ✅ 移除锁机制（并发控制由上层处理）
3. ✅ 移除数值解释文本
4. ✅ 权限校验移到路由层
5. ✅ 返回数据结构规范化（使用 Pydantic Schema）
6. ✅ 字段名统一规范

## 新增文件

### 1. Schema 层 - `app/schemas/cloud_monitor_schema.py`
定义请求和响应的数据模型：
- `BandwidthQueryRequest`: 请求参数验证
- `BandwidthRecord`: 单条带宽记录（统一字段）
- `AliyunBandwidthSummary`: 阿里云汇总信息
- `BandwidthQueryResponse`: 最终响应结构

**统一字段名：**
| 字段 | 说明 | 阿里云原字段 | 华为云原字段 |
|------|------|-------------|-------------|
| eip_id | EIP/GEIP ID | AllocationId | id |
| eip_address | IP 地址 | IpAddress | ip_address |
| eip_name | EIP/GEIP 名称 | Name | name |
| target_instance_id | 绑定实例ID | target_instance_id | target_instance_id |
| target_instance_name | 绑定实例名称 | target_instance_name | target_instance_name |
| instance_type | 实例类型 | InstanceType | associate_instance_type |
| query_bandwidth | 查询时段带宽 | query_bandwidth | query_bandwidth |
| previous_day_bandwidth | 昨日带宽 | previous_day_bandwidth | previous_day_bandwidth |
| bandwidth_delta | 带宽差值 | bandwidth_delta | bandwidth_delta |

### 2. Service 层 - `app/services/cloud_monitor_new_service.py`
核心业务逻辑：
- `query_bwp_rank_v2()`: 统一入口
- `_query_aliyun_bwp_rank()`: 阿里云处理
- `_query_huawei_bwp_rank()`: 华为云处理
- `_normalize_aliyun_dataframe()`: 阿里云字段规范化
- `_normalize_huawei_dataframe()`: 华为云字段规范化
- `_convert_to_response()`: DataFrame 转换为响应对象

**返回格式：**
```python
api_response_custom(
    status=200,
    code="success",
    message="查询成功",
    data=response.model_dump(),
    # 阿里云特有属性（可选）
    aliyun_bandwidth_package_attrs={
        "bandwidth_spec_mbps": 100,
        "cbwp_name": "测试带宽包",
        "cbwp_id": "cbwp-xxx",
        "region_id": "cn-hangzhou"
    }
)
```

### 3. Router 层 - `app/routes/cloud_monitor_v2.py`
HTTP 路由处理：
- `/api/bwp/v2` (POST)
- 参数验证（Pydantic）
- 权限校验
- 异常处理

## 使用示例

### 阿里云查询
```json
POST /api/bwp/v2
{
    "account": "aliyun_prod",
    "cbwp_id": "cbwp-xxx",
    "direction": "out",
    "datetime": "2024-06-15T14:30",
    "display_size": 100,
    "region_id": "cn-hangzhou"
}
```

### 华为云查询
```json
POST /api/bwp/v2
{
    "account": "huawei_prod",
    "cbwp_id": "gbwp-xxx",
    "direction": "out",
    "datetime": "2024-06-15T14:30",
    "display_size": 100
}
```

## 返回示例

### 阿里云响应
```json
{
    "code": "success",
    "message": "查询成功",
    "data": {
        "has_data": true,
        "table_data": [
            {
                "eip_id": "eip-xxx",
                "eip_address": "1.2.3.4",
                "eip_name": "测试EIP",
                "target_instance_id": "i-xxx",
                "target_instance_name": "测试ECS",
                "instance_type": "EcsInstance",
                "query_bandwidth": 10.5,
                "previous_day_bandwidth": 8.2,
                "bandwidth_delta": 2.3
            }
        ],
        "summary": {
            "total_current_mbps": 50.0,
            "total_ratio_percent": 80.5,
            "bandwidth_spec_mbps": 100,
            "cbwp_name": "测试带宽包"
        }
    },
    "aliyun_bandwidth_package_attrs": {
        "bandwidth_spec_mbps": 100,
        "cbwp_name": "测试带宽包",
        "cbwp_id": "cbwp-xxx",
        "region_id": "cn-hangzhou"
    },
    "trace_id": "xxx"
}
```

### 华为云响应
```json
{
    "code": "success",
    "message": "查询成功",
    "data": {
        "has_data": true,
        "table_data": [
            {
                "eip_id": "geip-xxx",
                "eip_address": "1.2.3.4",
                "eip_name": "测试GEIP",
                "target_instance_id": "ecs-xxx",
                "target_instance_name": "测试ECS",
                "instance_type": "ECS",
                "query_bandwidth": 10.5,
                "previous_day_bandwidth": 8.2,
                "bandwidth_delta": 2.3,
                "access_site": "cn-north-4"
            }
        ],
        "summary": null
    },
    "trace_id": "xxx"
}
```

## 下一步优化

1. [ ] 将路由合并到 `cloud_monitor.py`（替换旧接口）
2. [ ] 添加单元测试
3. [ ] 添加日志记录
4. [ ] 考虑添加缓存机制
5. [ ] 添加查询超时控制
6. [ ] 完善异常处理和错误码

## 注意事项

1. **字段映射**：确保阿里云和华为云的字段正确映射到统一字段
2. **空值处理**：部分字段可能为空，需做好 None 处理
3. **数值精度**：带宽值保留 2 位小数
4. **分页处理**：display_size 限制返回数量
5. **权限校验**：路由层必须校验用户权限
6. **异常处理**：捕获并转换自定义异常
