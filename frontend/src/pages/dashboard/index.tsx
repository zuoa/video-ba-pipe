import { getDateLocale, tr, trf } from '@/i18n/tr';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Row, Col } from 'antd';
import { history } from '@umijs/max';
import {
  AlertOutlined,
  ApartmentOutlined,
  ExperimentOutlined,
  ExclamationCircleOutlined,
  SyncOutlined,
  VideoCameraOutlined,
} from '@ant-design/icons';
import {
  getVideoSources,
  getWorkflows,
  getAlgorithms,
  getModels,
  getTodayAlertsCount,
  getAlerts,
  getSystemMetrics,
} from '@/services/api';
import Button from '@/components/common/AppButton';
import { StatusBadge } from '@/components/common';
import StatCard from './components/StatCard';
import ChannelAlertChart from './components/ChannelAlertChart';
import AlertTrendChart from './components/AlertTrendChart';
import LatestAlertTicker from './components/LatestAlertTicker';
import SystemMonitor from './components/SystemMonitor';
import type { SystemMetrics } from './components/SystemMonitor';
import type {
  TickerAlert as AlertType,
  TickerTask as TaskType,
} from './components/LatestAlertTicker';
import './index.css';

interface NetworkCounterSample {
  sampledAtMs: number;
  bytesSent: number;
  bytesReceived: number;
  scope?: string;
  interfacesKey: string;
}

const formatLocalDateTime = (date: Date) => {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
};

const getTodayAlertsDrilldownUrl = (bounds?: { start: string; end: string } | null) => {
  if (bounds?.start && bounds?.end) {
    const params = new URLSearchParams({
      time_range: 'custom',
      start_time: bounds.start,
      end_time: bounds.end,
    });
    return `/alerts?${params.toString()}`;
  }
  const now = new Date();
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 0, 0);
  const end = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 23, 59, 59);
  const params = new URLSearchParams({
    time_range: 'custom',
    start_time: formatLocalDateTime(start),
    end_time: formatLocalDateTime(end),
  });
  return `/alerts?${params.toString()}`;
};

const createNetworkCounterSample = (
  metrics: SystemMetrics,
  sampledAtMs: number,
): NetworkCounterSample => ({
  sampledAtMs,
  bytesSent: metrics.network.bytes_sent,
  bytesReceived: metrics.network.bytes_received,
  scope: metrics.network.scope,
  interfacesKey: metrics.network.active_interfaces.join(','),
});

const applyMeasuredNetworkRates = (
  metrics: SystemMetrics,
  previous: NetworkCounterSample | null,
  current: NetworkCounterSample,
): SystemMetrics => {
  const elapsedSeconds = previous
    ? (current.sampledAtMs - previous.sampledAtMs) / 1000
    : 0;
  const isSameCounterSeries = previous
    && previous.scope === current.scope
    && previous.interfacesKey === current.interfacesKey;
  const countersAreMonotonic = previous
    && current.bytesSent >= previous.bytesSent
    && current.bytesReceived >= previous.bytesReceived;
  const canMeasureRate = Boolean(
    isSameCounterSeries && countersAreMonotonic && elapsedSeconds > 0,
  );

  const uploadRate = canMeasureRate && previous
    ? Math.round((current.bytesSent - previous.bytesSent) / elapsedSeconds)
    : 0;
  const downloadRate = canMeasureRate && previous
    ? Math.round((current.bytesReceived - previous.bytesReceived) / elapsedSeconds)
    : 0;

  return {
    ...metrics,
    network: {
      ...metrics.network,
      upload_bytes_per_second: uploadRate,
      download_bytes_per_second: downloadRate,
      rate_sampled: canMeasureRate,
    },
  };
};

export default function Dashboard() {
  const [stats, setStats] = useState({
    totalSources: 0,
    runningSources: 0,
    errorSources: 0,
    totalWorkflows: 0,
    activeWorkflows: 0,
    templateWorkflows: 0,
    totalAlgorithms: 0,
    totalModels: 0,
    todayAlerts: 0,
  });
  const [todayBounds, setTodayBounds] = useState<{ start: string; end: string } | null>(null);
  const [alerts, setAlerts] = useState<AlertType[]>([]);
  const [tasks, setTasks] = useState<TaskType[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);
  const [systemMetrics, setSystemMetrics] = useState<SystemMetrics | null>(null);
  const [systemMetricsLoading, setSystemMetricsLoading] = useState(true);
  const [systemMetricsError, setSystemMetricsError] = useState('');
  const networkSampleRef = useRef<NetworkCounterSample | null>(null);

  const loadDashboardData = useCallback(async (options?: { silent?: boolean }) => {
    const silent = Boolean(options?.silent);
    try {
      if (!silent) {
        setRefreshing(true);
      }

      const [
        sources,
        workflows,
        algorithms,
        modelsResponse,
        alertsResponse,
        todayAlertsResponse,
      ] = await Promise.all([
        getVideoSources(),
        getWorkflows(),
        getAlgorithms(),
        getModels(),
        getAlerts({ page: 1, per_page: 3 }),
        getTodayAlertsCount(),
      ]);

      const sourceList = sources || [];
      const runningSources = sourceList.filter(
        (source) => source.status?.toUpperCase() === 'RUNNING',
      ).length;
      const errorSources = sourceList.filter(
        (source) => source.status?.toUpperCase() === 'ERROR',
      ).length;
      const workflowList = workflows || [];
      const runtimeWorkflows = workflowList.filter((workflow) => !workflow.is_template);
      const templateWorkflows = workflowList.filter((workflow) => workflow.is_template);
      const totalModels = Array.isArray(modelsResponse?.models)
        ? modelsResponse.models.length
        : Number(modelsResponse?.total) || 0;

      setStats({
        totalSources: sourceList.length,
        runningSources,
        errorSources,
        totalWorkflows: runtimeWorkflows.length,
        activeWorkflows: runtimeWorkflows.filter((workflow) => workflow.is_active).length,
        templateWorkflows: templateWorkflows.length,
        totalAlgorithms: algorithms?.length || 0,
        totalModels,
        todayAlerts: todayAlertsResponse?.count || 0,
      });

      if (todayAlertsResponse?.start && todayAlertsResponse?.end) {
        setTodayBounds({
          start: String(todayAlertsResponse.start),
          end: String(todayAlertsResponse.end),
        });
      }

      setTasks(sourceList);
      setAlerts(alertsResponse?.data || []);
      setLastUpdatedAt(new Date());
    } catch (error) {
      console.error('加载仪表盘数据失败:', error);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    loadDashboardData();

    const interval = window.setInterval(() => {
      if (!document.hidden) {
        loadDashboardData({ silent: true });
      }
    }, 30000);

    return () => window.clearInterval(interval);
  }, [loadDashboardData]);

  useEffect(() => {
    let cancelled = false;
    let refreshTimer: ReturnType<typeof setTimeout>;

    const loadSystemMetrics = async () => {
      try {
        if (!document.hidden) {
          const response = await getSystemMetrics();
          if (!cancelled) {
            const nextMetrics = (response?.data || null) as SystemMetrics | null;
            if (nextMetrics) {
              const currentSample = createNetworkCounterSample(
                nextMetrics,
                performance.now(),
              );
              setSystemMetrics(applyMeasuredNetworkRates(
                nextMetrics,
                networkSampleRef.current,
                currentSample,
              ));
              networkSampleRef.current = currentSample;
            } else {
              setSystemMetrics(null);
              networkSampleRef.current = null;
            }
            setSystemMetricsError('');
          }
        }
      } catch (error) {
        console.error('加载系统状态失败:', error);
        if (!cancelled) {
          setSystemMetricsError(tr("无法读取系统指标，请检查服务权限或稍后重试。"));
        }
      } finally {
        if (!cancelled) {
          setSystemMetricsLoading(false);
          refreshTimer = setTimeout(loadSystemMetrics, 5000);
        }
      }
    };

    loadSystemMetrics();

    return () => {
      cancelled = true;
      clearTimeout(refreshTimer);
    };
  }, []);

  const healthTone = stats.errorSources > 0
    ? 'danger'
    : stats.runningSources > 0
      ? 'success'
      : 'muted';
  const healthLabel = stats.errorSources > 0
    ? trf("__VAR0__ 路通道异常", [stats.errorSources])
    : stats.totalSources === 0
      ? tr("待接入视频源")
      : stats.runningSources > 0
        ? tr("运行链路正常")
        : tr("通道待启动");

  return (
    <div className="dashboard-page">
      <header className="dashboard-overview-bar">
        <div className="dashboard-overview-bar__left">
          <span className="dashboard-overview-bar__eyebrow">LIVE OPERATIONS</span>
          <div className="dashboard-overview-bar__title-row">
            <h1 className="dashboard-overview-bar__title">{tr("运行态势总览")}</h1>
            <StatusBadge
              status={stats.errorSources > 0 ? 'ERROR' : stats.runningSources > 0 ? 'RUNNING' : 'STOPPED'}
              tone={healthTone}
              size="small"
              text={healthLabel}
            />
          </div>
        </div>
        <div className="dashboard-overview-bar__actions">
          {lastUpdatedAt ? (
            <span className="dashboard-overview-bar__updated">
              {tr("更新于")}{' '}
              <time dateTime={lastUpdatedAt.toISOString()}>
                {lastUpdatedAt.toLocaleTimeString(getDateLocale(), { hour12: false })}
              </time>
            </span>
          ) : null}
          {stats.errorSources > 0 ? (
            <Button
              size="small"
              tone="danger"
              variant="outline"
              icon={<ExclamationCircleOutlined />}
              onClick={() => history.push('/video-sources?status=ERROR')}
            >
              {trf("排查异常通道 (__VAR0__)", [stats.errorSources])}
            </Button>
          ) : null}
          <Button
            size="small"
            icon={<SyncOutlined spin={refreshing} />}
            loading={refreshing}
            onClick={() => loadDashboardData()}
          >
            {tr("刷新")}
          </Button>
        </div>
      </header>

      {/* 资产概览：所有核心指标卡支持下钻至对应业务视图 */}
      <Row gutter={[14, 14]} className="dashboard-stats-row">
        <Col xs={24} sm={12} lg={6}>
          <StatCard
            icon={<VideoCameraOutlined />}
            title={tr("视频源")}
            value={`${stats.runningSources} / ${stats.totalSources}`}
            subtitle={tr("运行中 / 总数")}
            iconBgColor="var(--app-night)"
            onClick={() => history.push('/video-sources')}
            badge={stats.errorSources > 0 ? (
              <button
                type="button"
                className="dashboard-inline-alert-pill"
                onClick={(event) => {
                  event.stopPropagation();
                  history.push('/video-sources?status=ERROR');
                }}
              >
                {trf("__VAR0__ 异常", [stats.errorSources])}
              </button>
            ) : undefined}
          />
        </Col>
        <Col xs={24} sm={12} lg={6}>
          <StatCard
            icon={<ApartmentOutlined />}
            title={tr("算法编排")}
            value={`${stats.activeWorkflows} / ${stats.totalWorkflows}`}
            subtitle={stats.templateWorkflows > 0
              ? trf("运行中 / 总数 · 模板 __VAR0__", [stats.templateWorkflows])
              : tr("启用中 / 总数")}
            iconBgColor="#203b48"
            onClick={() => history.push('/workflows')}
          />
        </Col>
        <Col xs={24} sm={12} lg={6}>
          <StatCard
            icon={<ExperimentOutlined />}
            title={tr("算法与模型")}
            value={stats.totalAlgorithms + stats.totalModels}
            subtitle={trf("算法 __VAR0__ · 模型 __VAR1__", [stats.totalAlgorithms, stats.totalModels])}
            iconBgColor="#2f5f68"
            onClick={() => history.push('/algorithms')}
          />
        </Col>
        <Col xs={24} sm={12} lg={6}>
          <StatCard
            icon={<AlertOutlined />}
            title={tr("今日告警")}
            value={stats.todayAlerts}
            subtitle={tr("今日累计触发")}
            iconBgColor="var(--app-danger)"
            onClick={() => history.push(getTodayAlertsDrilldownUrl(todayBounds))}
            footer={(
              <LatestAlertTicker
                alerts={alerts}
                tasks={tasks}
                loading={loading}
                maxItems={3}
              />
            )}
          />
        </Col>
      </Row>

      <SystemMonitor
        metrics={systemMetrics}
        loading={systemMetricsLoading}
        error={systemMetricsError}
      />

      {/* 告警趋势和通道告警 */}
      <Row gutter={[14, 14]} className="dashboard-insights-row">
        <Col xs={24} lg={12}>
          <AlertTrendChart />
        </Col>
        <Col xs={24} lg={12}>
          <ChannelAlertChart />
        </Col>
      </Row>
    </div>
  );
}
