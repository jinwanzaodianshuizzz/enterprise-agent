"""Redis 集成测试包（Phase 0.5D-01）。

真实 Redis 测试实例（``deploy/compose/compose.test.yaml`` 的 ``redis-test``，
本机 16379）—— **不 mock、不用 fakeredis**（测试规范 §4.2 / §5.2）：
替身会掩盖真实行为，错误分类不能等到真正故障时才第一次被验证。
"""
