import { useEffect, useMemo, useState } from 'react';
import { InfoCircleOutlined } from '@ant-design/icons';
import { Segmented } from 'antd';
import { tr, trf } from '@/i18n/tr';
import { getFlowTrend, type FlowSummary, type FlowTrendPeriod, type FlowTrendResponse, type FlowWorkflow } from '@/services/people-flow';
import FlowChart, {
  FlowHeatmap, FlowLegend, hourLabel, type FlowChartBucket, type FlowChartType, type FlowPoint, type FlowTrendMetric,
} from './FlowChart';
import { FlowTrendInsights } from './FlowReports';

const DAY_HOURS = Array.from({ length: 24 }, (_, hour) => hour);
const RANGE_REFRESH_MS = 60000;

function useRangeTrend(date: string, workflows: FlowWorkflow[], period: FlowTrendPeriod, includeUnique: boolean, revision: number) {
  const ids = useMemo(() => workflows.map(({ id }) => id).sort((a, b) => a - b).join(','), [workflows]);
  const key = `${date}/${ids}/${period}/${includeUnique}`;
  const [result, setResult] = useState<{ key: string; trend?: FlowTrendResponse; failed?: boolean }>();

  useEffect(() => {
    if (!ids || period === 'day') return;
    const rangePeriod = period;
    const controller = new AbortController();
    const workflowIds = ids.split(',').map(Number);
    let timer: number;
    let live = true;

    async function refresh() {
      if (!document.hidden) {
        try {
          const trend = await getFlowTrend(date, workflowIds, rangePeriod, includeUnique, controller.signal);
          if (controller.signal.aborted) return;
          live = trend.live;
          setResult({ key, trend });
        } catch {
          if (controller.signal.aborted) return;
          setResult((last) => ({ key, trend: last?.key === key ? last.trend : undefined, failed: true }));
        }
      }
      if (live) timer = window.setTimeout(refresh, RANGE_REFRESH_MS);
    }

    refresh();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [date, ids, includeUnique, key, period, revision]);

  return result?.key === key ? result : undefined;
}

export default function FlowTrend({
  date, workflows, revision, loading, summary, points, entered, entryPeak, showDedup, dedupUnavailable, numbers, percentChange,
}: {
  date: string;
  workflows: FlowWorkflow[];
  revision: number;
  loading: boolean;
  summary?: FlowSummary;
  points: FlowPoint[];
  entered: number;
  entryPeak?: FlowPoint;
  showDedup: boolean;
  dedupUnavailable: boolean;
  numbers: Intl.NumberFormat;
  percentChange: Intl.NumberFormat;
}) {
  const [period, setPeriod] = useState<FlowTrendPeriod>('day');
  const [metric, setMetric] = useState<FlowTrendMetric>('flow');
  const [chartType, setChartType] = useState<FlowChartType>('line');
  const isDay = period === 'day';
  const effectiveMetric = !showDedup && metric === 'uv' ? 'flow' : metric;
  const range = useRangeTrend(date, workflows, period, effectiveMetric === 'uv', revision);
  const rangeBuckets = range?.trend?.buckets;
  const locale = numbers.resolvedOptions().locale;
  const { fullDate, shortDate, dayOfMonth, shortMonth, fullMonth } = useMemo(() => {
    const format = (options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat(locale, { timeZone: 'Asia/Shanghai', ...options });
    return {
      fullDate: format({ year: 'numeric', month: '2-digit', day: '2-digit' }),
      shortDate: format({ month: 'numeric', day: 'numeric' }),
      dayOfMonth: format({ day: 'numeric' }),
      shortMonth: format({ month: 'short' }),
      fullMonth: format({ year: 'numeric', month: 'long' }),
    };
  }, [locale]);
  const buckets = useMemo<FlowChartBucket[]>(() => {
    if (isDay) {
      return DAY_HOURS.map((hour) => ({
        label: hourLabel(hour),
        title: `${hourLabel(hour)} – ${hourLabel(hour + 1)}`,
        values: points[hour],
      }));
    }
    const axisDate = period === 'year' ? shortMonth : period === 'month' ? dayOfMonth : shortDate;
    return (rangeBuckets ?? []).map(({ start, values }) => ({
      label: axisDate.format(start * 1000),
      title: (period === 'year' ? fullMonth : fullDate).format(start * 1000),
      values,
    }));
  }, [isDay, period, points, rangeBuckets, fullDate, shortDate, dayOfMonth, shortMonth, fullMonth]);

  const rangeLabel = rangeBuckets?.length
    ? `${fullDate.format(rangeBuckets[0].start * 1000)} – ${fullDate.format(rangeBuckets[rangeBuckets.length - 1].end * 1000 - 1)}`
    : '';
  const hasData = isDay ? !!summary : !!range?.trend;
  const pending = isDay ? loading : loading || (!!workflows.length && !range);
  const hasCrossings = buckets.some(({ values }) => values && (values.in_count || values.out_count));
  const uniqueUnavailable = isDay ? dedupUnavailable : (
    buckets.some(({ values }) => values?.in_count) && !buckets.some(({ values }) => values?.new_visitors)
  );
  const modelName = summary?.dedup?.model_name;
  const note = (() => {
    if (!hasCrossings) return tr('所选时间内没有穿越记录');
    if (effectiveMetric === 'occupancy') {
      return isDay
        ? tr('日初按 0 计，以累计净流入估算在场，最低为 0')
        : tr('按日从 0 估算在场，显示区间内的最高值');
    }
    if (effectiveMetric === 'uv') {
      if (!isDay) return tr('按自然日去重后汇总，仅统计已完成去重的进入记录');
      return modelName
        ? trf('按自然日对所选点位的进入记录做 ReID 去重（__VAR0__）', [modelName])
        : tr('按自然日对所选点位的进入记录做 ReID 去重');
    }
    return tr('人次按计数线穿越记录累计');
  })();

  return (
    <section className="people-flow__panel people-flow__trend" aria-busy={pending}>
      <div className="people-flow__panel-head">
        <h2>{tr('客流趋势')}</h2>
        <div className="people-flow__trend-controls">
          <Segmented<FlowTrendPeriod>
            aria-label={tr('趋势周期')}
            value={period}
            onChange={setPeriod}
            options={[
              { label: tr('年'), value: 'year' },
              { label: tr('月'), value: 'month' },
              { label: tr('周'), value: 'week' },
              { label: tr('日'), value: 'day' },
            ]}
          />
          <Segmented<FlowChartType>
            aria-label={tr('图表类型')}
            value={chartType}
            onChange={setChartType}
            options={[
              { label: tr('折线图'), value: 'line' },
              { label: tr('柱状图'), value: 'bars' },
              { label: tr('分时客流热力图'), value: 'heatmap' },
            ]}
          />
        </div>
      </div>
      {isDay && <FlowTrendInsights summary={summary} entryPeak={entryPeak} entered={entered} numbers={numbers} percentChange={percentChange} />}
      <div className="people-flow__trend-toolbar">
        <Segmented<FlowTrendMetric>
          aria-label={tr('趋势指标')}
          value={effectiveMetric}
          onChange={setMetric}
          options={[
            { label: tr('进出客流'), value: 'flow' },
            { label: tr('估算在场'), value: 'occupancy' },
            ...(showDedup ? [{ label: tr('去重进入'), value: 'uv' as const }] : []),
          ]}
        />
        {chartType !== 'heatmap' && <FlowLegend metric={effectiveMetric} period={period} />}
      </div>
      {rangeLabel && <p className="people-flow__trend-range">{rangeLabel}</p>}
      {!hasData ? (
        <div className="people-flow__chart people-flow__chart-empty" role="status">
          {pending ? tr('正在读取客流…') : tr('趋势数据暂不可用')}
        </div>
      ) : effectiveMetric === 'uv' && uniqueUnavailable ? (
        <div className="people-flow__chart people-flow__chart-empty" role="status">{tr('去重结果暂未生成')}</div>
      ) : chartType === 'heatmap' ? (
        <FlowHeatmap key={`${date}/${period}`} buckets={buckets} metric={effectiveMetric} period={period} numbers={numbers} />
      ) : (
        <FlowChart
          key={`${date}/${period}/${effectiveMetric}`}
          buckets={buckets}
          metric={effectiveMetric}
          period={period}
          type={chartType}
          numbers={numbers}
          label={tr('客流趋势，使用方向键查看各时段')}
        />
      )}
      {hasData && (
        <div className="people-flow__chart-foot">
          <InfoCircleOutlined aria-hidden="true" />
          <span>{range?.failed ? tr('客流更新失败，正在显示上次数据') : note}</span>
        </div>
      )}
    </section>
  );
}
