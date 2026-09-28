export type MemoryHealthData = {
  episodes: number; embedded: number; pending: number; summaries: number;
  backend: string; faissAvailable: boolean;
};

export function MemoryHealth({ data }: { data: MemoryHealthData }) {
  return <section className="panel" data-resource="memory-health">
    <h2>记忆检索与摘要状态</h2>
    <p>已保存 {data.episodes} 条对话记忆；匹配当前向量模型 {data.embedded} 条，待建立向量 {data.pending} 条。</p>
    <p>已有 {data.summaries} 个会话摘要。摘要在后续聊天达到阈值时生成，可在用量统计中查看记忆调用。</p>
    <p>检索引擎：{data.backend === 'faiss-hnsw' ? 'FAISS / HNSW' : '完整向量扫描'}。</p>
    <p className="muted">向量和摘要保存在本机数据库。搜索按工作区、渠道和联系人隔离，关键词结果会一起参与排序。</p>
    {!data.faissAvailable && <p className="muted">此安装未包含 FAISS 加速组件，仍可使用完整向量扫描。</p>}
    <p className="muted">先保存设置，再测试向量接口和建立向量；切换模型后需重新建立。索引按需加载，重启后从已保存向量重建。</p>
  </section>;
}
