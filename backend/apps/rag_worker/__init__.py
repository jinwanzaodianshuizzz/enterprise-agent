"""RAG Worker 入口 —— 知识库文档处理进程。

消费知识库文档处理任务：文档解析（MinerU）、Chunk 切分、Embedding（Ollama +
Qwen3-Embedding）、Milvus Dense + BM25 Sparse 混合索引构建与增量索引维护。

安全约束：知识库过滤条件必须由服务端构建，不允许 LLM 决定检索权限；检索完成后
仍需权限复核。RAG 与 Agent 执行路径分离，Worker 不直接驱动 Agent 推理。
"""
