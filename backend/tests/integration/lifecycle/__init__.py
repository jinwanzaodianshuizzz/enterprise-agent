"""生命周期集成测试包。

（Phase 0.6-01 · EA-0601-T07 · Issue #69）

**为什么单独成包**：本套件同时需要 **真实 PostgreSQL**（临时库）与
**真实 Redis**（独立测试实例），而两者的隔离约定分别住在
``tests/integration/database/`` 与 ``tests/integration/redis/``。
把夹具**复用**过来，而不是把两套隔离机制揉进一个目录 ——
揉在一起会让「哪个目录负责哪种隔离」变得不可读。
"""
