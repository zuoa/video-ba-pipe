import React, { useEffect, useState } from 'react';
import { Alert, DatePicker, Space, Table, Typography } from 'antd';
import dayjs, { Dayjs } from 'dayjs';
import { tr, trf } from '@/i18n/tr';
import { AppButton as Button, AppEmptyState, AppModal } from '@/components/common';
import { getWorkflowPeopleCounts, PeopleCountSummary } from '@/services/api';
import CountingGateEditor, { CountingGate } from './CountingGateEditor';

type TimeRange = [Dayjs, Dayjs];
type GateEditorProps = React.ComponentProps<typeof CountingGateEditor>;

function PeopleCountHistory({ workflowId, nodeId, sourceNames, gates, onClose }: {
  workflowId: number;
  nodeId: string;
  sourceNames: Record<string, string>;
  gates: CountingGate[];
  onClose: () => void;
}) {
  const [range, setRange] = useState<TimeRange>(() => [dayjs().startOf('day'), dayjs().add(1, 'day').startOf('day')]);
  const [refresh, setRefresh] = useState(0);
  const [rows, setRows] = useState<PeopleCountSummary[]>([]);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(true);
  const start = range[0].valueOf() / 1000;
  const end = range[1].valueOf() / 1000;
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(false);
    getWorkflowPeopleCounts(workflowId, { node_id: nodeId, start, end }, controller.signal).then(result => {
      if (!controller.signal.aborted) setRows(result.gates);
    }).catch(() => {
      if (!controller.signal.aborted) {
        setRows([]);
        setError(true);
      }
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [workflowId, nodeId, start, end, refresh]);

  return (
    <AppModal
      open
      kind="detail"
      size="lg"
      title={tr("分门客流统计")}
      description={tr("按时间范围查看各计数线的进入与离开统计")}
      width={680}
      onCancel={onClose}
      footer={null}
    >
      <Space wrap style={{ marginBottom: 14 }}>
        <DatePicker.RangePicker
          showTime
          allowClear={false}
          value={range}
          onChange={value => {
            if (value?.[0] && value[1] && value[0].isBefore(value[1])) setRange([value[0], value[1]]);
          }}
        />
        <Button onClick={() => setRefresh(value => value + 1)}>{tr("刷新")}</Button>
      </Space>
      {error && <Alert type="error" message={tr("客流统计加载失败")} showIcon style={{ marginBottom: 12 }} />}
      <Table
        size="small"
        loading={loading}
        dataSource={rows}
        rowKey={row => `${row.source_id}:${row.gate_id}`}
        pagination={{ pageSize: 10, hideOnSinglePage: true }}
        locale={{ emptyText: <AppEmptyState compact title={tr("所选时间内没有穿越记录")} /> }}
        columns={[
          { title: tr("视频源"), dataIndex: 'source_id', render: id => sourceNames[id] || String(id) },
          { title: tr("计数线名称"), dataIndex: 'gate_name', render: (name, row) => gates.find(gate => gate.gate_id === row.gate_id)?.name || name },
          { title: tr("进入"), dataIndex: 'in_count', align: 'right' },
          { title: tr("离开"), dataIndex: 'out_count', align: 'right' },
        ]}
      />
    </AppModal>
  );
}

export default function PeopleCountingControls({ value = [], onChange, sourceId, regions, workflowId, nodeId, sourceNames }: {
  value?: CountingGate[];
  onChange?: (gates: CountingGate[]) => void;
  sourceId?: number;
  regions: GateEditorProps['regions'];
  workflowId?: number;
  nodeId: string;
  sourceNames: Record<string, string>;
}) {
  const [editing, setEditing] = useState(false);
  const [history, setHistory] = useState(false);
  return (
    <>
      <Space wrap>
        <Button type="primary" onClick={() => setEditing(true)} disabled={!sourceId && value.length === 0}>
          {value.length ? tr("编辑计数线") : tr("绘制客流计数线")}
        </Button>
        {workflowId && <Button onClick={() => setHistory(true)}>{tr("查看客流统计")}</Button>}
        <Typography.Text type="secondary">{trf("已配置 __VAR0__ 条计数线", [value.length])}</Typography.Text>
      </Space>
      {editing && (
        <CountingGateEditor key={sourceId} sourceId={sourceId} regions={regions} initialGates={value}
          onClose={() => setEditing(false)}
          onSave={gates => { onChange?.(gates); setEditing(false); }}
        />
      )}
      {history && workflowId && (
        <PeopleCountHistory workflowId={workflowId} nodeId={nodeId} sourceNames={sourceNames} gates={value}
          onClose={() => setHistory(false)}
        />
      )}
    </>
  );
}
