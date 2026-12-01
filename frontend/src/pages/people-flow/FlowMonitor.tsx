import { useEffect, useState } from 'react';
import { ArrowRightOutlined, ExpandOutlined, ExportOutlined, ImportOutlined, SwapOutlined, VideoCameraOutlined } from '@ant-design/icons';
import { Dropdown } from 'antd';
import { getDateLocale, tr } from '@/i18n/tr';
import type { FlowCounts, FlowWorkflow } from '@/services/people-flow';

interface Snapshot {
  url: string;
  updatedAt: string | null;
  detection: boolean;
}

function SourceSnapshot({ source }: { source: NonNullable<FlowWorkflow['source']> }) {
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    let timer: number;
    let currentUrl: string | undefined;
    const controller = new AbortController();
    const filename = `${encodeURIComponent(source.source_code)}.jpg`;

    async function refresh() {
      if (!document.hidden) {
        let loaded = false;
        for (const directory of ['detection_snapshots', 'snapshots']) {
          try {
            const response = await fetch(`/api/image/${directory}/${filename}`, {
              signal: controller.signal,
              cache: 'no-cache',
            });
            if (!response.ok || !response.headers.get('content-type')?.startsWith('image/')) continue;
            const blob = await response.blob();
            if (controller.signal.aborted) return;
            const nextUrl = URL.createObjectURL(blob);
            if (currentUrl) URL.revokeObjectURL(currentUrl);
            currentUrl = nextUrl;
            setSnapshot({ url: nextUrl, updatedAt: response.headers.get('last-modified'), detection: directory === 'detection_snapshots' });
            loaded = true;
            break;
          } catch {
            if (controller.signal.aborted) return;
          }
        }
        setUnavailable(!loaded);
      }
      timer = window.setTimeout(refresh, 5000);
    }

    refresh();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      if (currentUrl) URL.revokeObjectURL(currentUrl);
    };
  }, [source.source_code]);

  const timestamp = snapshot?.updatedAt ? Date.parse(snapshot.updatedAt) : NaN;
  const updateTime = Number.isFinite(timestamp) ? new Intl.DateTimeFormat(getDateLocale(), {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  }).format(timestamp) : '';

  return (
    <div className="people-flow__snapshot">
      {snapshot ? <img src={snapshot.url} alt={source.name} /> : (
        <div className="people-flow__snapshot-empty">
          <VideoCameraOutlined />
          <span>{unavailable ? tr('暂无可用画面') : tr('正在读取画面')}</span>
        </div>
      )}
      <div className="people-flow__snapshot-head">
        <strong title={source.name}>{source.name}</strong>
        {snapshot?.detection && !unavailable && <span className="people-flow__snapshot-detection"><i />{tr('检测帧')}</span>}
        <span>{updateTime}</span>
      </div>
      {snapshot && (
        <div className="people-flow__snapshot-foot">
          <span>{unavailable ? tr('快照更新失败') : snapshot.detection ? tr('最新检测帧') : tr('原始快照')}</span>
          <a href={snapshot.url} target="_blank" rel="noreferrer" aria-label={tr('查看大图')} title={tr('查看大图')}>
            <ExpandOutlined />
          </a>
        </div>
      )}
    </div>
  );
}

export default function FlowMonitor({ workflows, workflow, onChange, counts, numbers, live }: {
  workflows: FlowWorkflow[];
  workflow?: FlowWorkflow;
  onChange: (id: number) => void;
  counts?: FlowCounts;
  numbers: Intl.NumberFormat;
  live: boolean;
}) {
  const metrics = [
    { label: live ? tr('今日进入') : tr('所选日进入'), value: counts?.in_count, tone: 'is-in', icon: <ImportOutlined /> },
    { label: live ? tr('今日离开') : tr('所选日离开'), value: counts?.out_count, tone: 'is-out', icon: <ExportOutlined /> },
    { label: live ? tr('今日净流入') : tr('所选日净流入'), value: counts && counts.in_count - counts.out_count, tone: 'is-occupancy', icon: <SwapOutlined /> },
  ];

  return (
    <section className="people-flow__panel people-flow__monitor">
      <div className="people-flow__panel-head">
        <h2>{tr('实时监测')}</h2>
        {workflows.length > 0 && (
          <Dropdown trigger={['click']} menu={{
            selectable: true,
            selectedKeys: workflow ? [String(workflow.id)] : [],
            items: workflows.map(({ id, name, source }) => ({
              key: String(id),
              label: source ? `${source.name} · ${name}` : name,
            })),
            onClick: ({ key }) => onChange(Number(key)),
          }}>
            <button type="button" className="people-flow__monitor-select" aria-label={tr('切换监测编排')} aria-haspopup="menu">
              {tr('查看全部')} <ArrowRightOutlined />
            </button>
          </Dropdown>
        )}
      </div>
      <div className="people-flow__monitor-content">
        {workflow?.source ? <SourceSnapshot key={workflow.source.id} source={workflow.source} /> : (
          <div className="people-flow__snapshot people-flow__snapshot-empty">
            <VideoCameraOutlined />
            <span>{workflow ? tr('暂无可用视频源') : tr('选择编排查看画面')}</span>
          </div>
        )}
        <div className="people-flow__monitor-metrics">
          {metrics.map((metric) => (
            <div key={metric.label} className={`people-flow__monitor-metric ${metric.tone}`}>
              <i>{metric.icon}</i>
              <div><span>{metric.label}</span><strong>{metric.value === undefined ? '—' : numbers.format(metric.value)}</strong></div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
