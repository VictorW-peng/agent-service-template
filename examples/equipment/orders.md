# 维修工单的查重和核对

设备示例把业务库当作工单端。业务确认需要报修且有已授权的设备时，在 `after_saved` 内先执行 `order_id = await ensure_order(run)`，再用独立事务归档报告。工单和本次尝试的回执一起提交。报告失败、用户停止、服务重启或删除会话都不会撤销已提交的工单。

用 HTTP 运行详情里的 `original_run_id` 和原设备信息查询业务库。下面的参数由核对人员从可信记录取得。

```sql
SELECT o.order_id, a.run_id
FROM equipment.work_orders AS o
JOIN equipment.order_attempts AS a USING (order_id)
WHERE o.original_run_id = :original_run_id AND o.workshop_id = :workshop_id
  AND o.device_id = :device_id AND o.operation = 'repair';
```

连续重试会先查同一业务键，命中后仅补记本轮回执。若并发创建，唯一约束保证只保留一张工单。手动再发相同问题会获得新的原始运行标识，可能再次报修。需要恢复原操作时请使用重试。

切换到外部工单服务时，将这四项传给支持查重的服务。提交后丢失响应时，先按原键核对。确定不存在才用原键补发。无法核实时保留未确认状态，由业务人员核对服务流水并按业务规则撤销多余工单，避免用新的请求反复创建。
