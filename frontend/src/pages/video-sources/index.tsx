import { tr, trf } from '@/i18n/tr';
import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { Input, Select, Space, message } from 'antd';
import { history, useLocation } from '@umijs/max';
import Button from '@/components/common/AppButton';
import {
  PlusOutlined,
  CloudDownloadOutlined,
  ScanOutlined,
  VideoCameraOutlined,
  SyncOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import {
  getVideoSources,
  createVideoSource,
  updateVideoSource,
  deleteVideoSource,
  getSourceHealth,
  getPreviewConfig,
  ensurePreviewPath,
  startVideoSourceNow,
} from '@/services/api';
import { AppModal, AppToolbar, PageHeader, useAppConfirm } from '@/components/common';
import SourceForm from './components/SourceForm';
import ImportSourcesModal from './components/ImportSourcesModal';
import OnvifScanModal from './components/OnvifScanModal';
import SourceTable from './components/SourceTable';
import SourceHealthModal from './components/SourceHealthModal';
import DetectionFrameModal from './components/DetectionFrameModal';
import WebRtcPreviewModal from './components/WebRtcPreviewModal';
import './index.css';

type StatusFilter = 'ALL' | 'RUNNING' | 'STARTING' | 'ERROR' | 'STOPPED';

const hasSensitiveStreamQuery = (value: string) =>
  /[a-z][a-z0-9+.-]*:\/\//i.test(value) || value.includes('@');

const normalizeStatus = (raw?: string) => {
  const upper = String(raw || 'STOPPED').toUpperCase();
  if (upper === 'RUNNING' || upper === 'STARTING' || upper === 'ERROR' || upper === 'DRAINING') {
    return upper;
  }
  return 'STOPPED';
};

const parseVideoSourcesStateFromSearch = (search: string) => {
  const params = new URLSearchParams(search);
  const rawQuery = params.get('q') || '';
  const rawStatus = (params.get('status') || 'ALL').toUpperCase();
  return {
    searchText: hasSensitiveStreamQuery(rawQuery) ? '' : rawQuery,
    statusFilter: (['ALL', 'RUNNING', 'STARTING', 'ERROR', 'STOPPED'].includes(rawStatus)
      ? rawStatus
      : 'ALL') as StatusFilter,
    typeFilter: params.get('type') || 'all',
    enabledFilter: params.get('enabled') || 'all',
  };
};

const buildVideoSourcesSearch = (
  searchText: string,
  statusFilter: StatusFilter,
  typeFilter: string,
  enabledFilter: string,
) => {
  const params = new URLSearchParams();
  const trimmedSearch = searchText.trim();
  if (trimmedSearch && !hasSensitiveStreamQuery(trimmedSearch)) {
    params.set('q', trimmedSearch);
  }
  if (statusFilter !== 'ALL') params.set('status', statusFilter);
  if (typeFilter !== 'all') params.set('type', typeFilter);
  if (enabledFilter !== 'all') params.set('enabled', enabledFilter);
  return params.toString() ? `?${params.toString()}` : '';
};

export default function VideoSources() {
  const location = useLocation();
  const initialState = useMemo(() => parseVideoSourcesStateFromSearch(location.search), []);
  const lastSyncedSearchRef = useRef(location.search);

  const [sources, setSources] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [searchText, setSearchText] = useState(initialState.searchText);
  const [statusFilter, setStatusFilter] = useState<StatusFilter>(initialState.statusFilter);
  const [typeFilter, setTypeFilter] = useState<string>(initialState.typeFilter);
  const [enabledFilter, setEnabledFilter] = useState<string>(initialState.enabledFilter);

  const [modalVisible, setModalVisible] = useState(false);
  const [importVisible, setImportVisible] = useState(false);
  const [onvifVisible, setOnvifVisible] = useState(false);
  const [previewVisible, setPreviewVisible] = useState(false);
  const [livePreviewVisible, setLivePreviewVisible] = useState(false);
  const [editingSource, setEditingSource] = useState<any>(null);
  const [previewSource, setPreviewSource] = useState<any>(null);
  const [livePreviewSource, setLivePreviewSource] = useState<any>(null);
  const [previewConfig, setPreviewConfig] = useState<any>({ webrtc_enabled: false });
  const [refreshingId, setRefreshingId] = useState<number | null>(null);
  const [startingId, setStartingId] = useState<number | null>(null);
  const [togglingId, setTogglingId] = useState<number | null>(null);
  const [healthModalVisible, setHealthModalVisible] = useState(false);
  const [healthDetail, setHealthDetail] = useState<any>(null);
  const [switchDecisionVisible, setSwitchDecisionVisible] = useState(false);
  const switchDecisionRef = useRef<{
    resolve: (value: boolean) => void;
    reject: (reason: symbol) => void;
  } | null>(null);
  const confirmAction = useAppConfirm();
  const streamSwitchCancelled = useRef(Symbol('stream-switch-cancelled'));

  // Re-hydrate filters when URL query changes externally (header links, dashboard drill-down, back/forward)
  useEffect(() => {
    if (location.search === lastSyncedSearchRef.current) return;
    const next = parseVideoSourcesStateFromSearch(location.search);
    const canonical = buildVideoSourcesSearch(
      next.searchText,
      next.statusFilter,
      next.typeFilter,
      next.enabledFilter,
    );
    lastSyncedSearchRef.current = canonical;
    setSearchText(next.searchText);
    setStatusFilter(next.statusFilter);
    setTypeFilter(next.typeFilter);
    setEnabledFilter(next.enabledFilter);
    if (canonical !== location.search) {
      history.replace(`${location.pathname}${canonical}`);
    }
  }, [location.pathname, location.search]);

  // Sync filters to URL without leaking stream URLs or embedded credentials into browser history/logs
  useEffect(() => {
    const nextSearch = buildVideoSourcesSearch(
      searchText,
      statusFilter,
      typeFilter,
      enabledFilter,
    );
    if (nextSearch !== lastSyncedSearchRef.current) {
      lastSyncedSearchRef.current = nextSearch;
      history.replace(`${location.pathname}${nextSearch}`);
    }
  }, [searchText, statusFilter, typeFilter, enabledFilter, location.pathname]);

  const requestStreamSwitchDecision = () => new Promise<boolean>((resolve, reject) => {
    switchDecisionRef.current = { resolve, reject };
    setSwitchDecisionVisible(true);
  });

  const finishStreamSwitchDecision = (switchImmediately?: boolean) => {
    const decision = switchDecisionRef.current;
    switchDecisionRef.current = null;
    setSwitchDecisionVisible(false);
    if (!decision) return;
    if (switchImmediately === undefined) {
      decision.reject(streamSwitchCancelled.current);
    } else {
      decision.resolve(switchImmediately);
    }
  };

  const loadPreviewConfig = useCallback(async () => {
    try {
      const cfg = await getPreviewConfig();
      setPreviewConfig(cfg || { webrtc_enabled: false });
    } catch {
      setPreviewConfig({ webrtc_enabled: false });
    }
  }, []);

  useEffect(() => {
    loadPreviewConfig();
  }, [loadPreviewConfig]);

  const loadSources = useCallback(async (options?: { silent?: boolean }) => {
    const silent = Boolean(options?.silent);
    if (!silent) {
      setRefreshing(true);
    }
    try {
      const data = await getVideoSources();
      setSources(data || []);
    } catch {
      if (!silent) {
        message.error(tr("加载视频源失败"));
      }
    } finally {
      setLoading(false);
      if (!silent) {
        setRefreshing(false);
      }
    }
  }, []);

  useEffect(() => {
    loadSources();
    const interval = window.setInterval(() => {
      if (!document.hidden) {
        loadSources({ silent: true });
      }
    }, 5000);
    return () => window.clearInterval(interval);
  }, [loadSources]);

  const statusCounts = useMemo(() => {
    const counts = { ALL: sources.length, RUNNING: 0, STARTING: 0, ERROR: 0, STOPPED: 0 };
    sources.forEach((src) => {
      const normalized = normalizeStatus(src.status);
      if (normalized === 'RUNNING') counts.RUNNING += 1;
      else if (normalized === 'STARTING' || normalized === 'DRAINING') counts.STARTING += 1;
      else if (normalized === 'ERROR') counts.ERROR += 1;
      else counts.STOPPED += 1;
    });
    return counts;
  }, [sources]);

  const filteredSources = useMemo(() => {
    const query = searchText.trim().toLowerCase();
    return sources.filter((src) => {
      if (statusFilter !== 'ALL') {
        const normalized = normalizeStatus(src.status);
        if (statusFilter === 'STARTING') {
          if (normalized !== 'STARTING' && normalized !== 'DRAINING') return false;
        } else if (normalized !== statusFilter) {
          return false;
        }
      }
      if (typeFilter !== 'all') {
        const srcType = String(src.source_type || 'rtsp').toLowerCase();
        if (srcType !== typeFilter) return false;
      }
      if (enabledFilter === 'enabled' && !src.enabled) return false;
      if (enabledFilter === 'disabled' && src.enabled) return false;
      if (query) {
        const haystack = [src.name, src.source_code, src.buffer_name, src.source_url]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        if (!haystack.includes(query)) return false;
      }
      return true;
    });
  }, [sources, statusFilter, typeFilter, enabledFilter, searchText]);

  const hasActiveFilters = Boolean(
    searchText.trim() || statusFilter !== 'ALL' || typeFilter !== 'all' || enabledFilter !== 'all',
  );

  const clearFilters = () => {
    setSearchText('');
    setStatusFilter('ALL');
    setTypeFilter('all');
    setEnabledFilter('all');
  };

  const handleCreate = () => {
    setEditingSource(null);
    setModalVisible(true);
  };

  const handleOpenImport = () => {
    setImportVisible(true);
  };

  const handleEdit = (record: any) => {
    setEditingSource(record);
    setModalVisible(true);
  };

  const executeToggleEnabled = async (record: any, nextEnabled: boolean) => {
    setTogglingId(record.id);
    try {
      await updateVideoSource(record.id, { enabled: nextEnabled });
      message.success(nextEnabled ? tr("视频源已启用") : tr("视频源已禁用"));
      await loadSources({ silent: true });
    } catch (error: any) {
      const errMsg = error?.response?.data?.error || error?.data?.error;
      message.error(errMsg || tr("更新失败"));
    } finally {
      setTogglingId(null);
    }
  };

  const handleToggleEnabled = (record: any, nextEnabled: boolean) => {
    const normalized = normalizeStatus(record.status);
    if (!nextEnabled && (normalized === 'RUNNING' || normalized === 'STARTING' || normalized === 'DRAINING')) {
      confirmAction({
        tone: 'warning',
        title: tr("停用视频源"),
        objectName: record.name || trf("视频源 #__VAR0__", [record.id]),
        description: tr("停用后将停止当前视频流解码，并暂停关联工作流的实时分析。"),
        confirmText: tr("确认停用"),
        onConfirm: () => executeToggleEnabled(record, false),
      });
      return;
    }
    void executeToggleEnabled(record, nextEnabled);
  };

  const handleDelete = (id: number) => {
    const source = sources.find((item) => item.id === id);
    confirmAction({
      title: tr("删除视频源"),
      objectName: source?.name || trf("视频源 #__VAR0__", [id]),
      description: tr("删除后，关联的工作流将无法继续读取该视频源。"),
      onConfirm: async () => {
        try {
          await deleteVideoSource(id);
          message.success(tr("视频源删除成功"));
          loadSources({ silent: true });
        } catch {
          message.error(tr("删除失败"));
        }
      },
    });
  };

  const handleSubmit = async (values: any) => {
    try {
      if (editingSource) {
        const isV4l2 = values.source_type === 'v4l2';
        const streamUrlChanged = String(values.source_url || '') !== String(
          editingSource.source_url || '',
        );
        const switchImmediately = streamUrlChanged && !isV4l2
          ? await requestStreamSwitchDecision()
          : (streamUrlChanged && isV4l2 ? true : undefined);
        const result: any = await updateVideoSource(editingSource.id, {
          ...values,
          ...(streamUrlChanged
            ? { switch_stream_immediately: switchImmediately }
            : {}),
        });
        message.success(result?.message || tr("视频源更新成功"));
      } else {
        await createVideoSource(values);
        message.success(tr("视频源创建成功"));
      }
      setModalVisible(false);
      loadSources({ silent: true });
    } catch (error: any) {
      if (error === streamSwitchCancelled.current) {
        throw error;
      }
      const errMsg = error?.response?.data?.error;
      message.error(errMsg || (editingSource ? tr("更新失败") : tr("创建失败")));
      throw error;
    }
  };

  const handlePreview = (source: any) => {
    setPreviewSource(source);
    setPreviewVisible(true);
  };

  const handleLivePreview = async (source: any) => {
    if (source?.source_type === 'v4l2' || source?.webrtc_preview_supported === false) {
      message.info(tr("本地直连设备源不支持 WebRTC 实时预览，请使用「最新检测帧」预览"));
      return;
    }
    if (!previewConfig?.webrtc_enabled) {
      message.warning(tr("未启用 WebRTC 实时预览，请在系统配置中开启 MediaMTX"));
      return;
    }
    try {
      await ensurePreviewPath(source.id);
      setLivePreviewSource(source);
      setLivePreviewVisible(true);
    } catch {
      message.error(tr("实时预览路径注册失败，请检查 MediaMTX 服务与视频源配置"));
    }
  };

  const handleRefreshStatus = async (source: any) => {
    setRefreshingId(source.id);
    try {
      const detail = await getSourceHealth(source.id);
      setHealthDetail({ ...detail, _name: source.name });
      setHealthModalVisible(true);
      loadSources({ silent: true });
    } catch (error) {
      const detail = (error as any)?.response?.data?.error;
      message.error(detail || tr("探测状态失败"));
    } finally {
      setRefreshingId(null);
    }
  };

  const handleRetryHealth = () => {
    const sourceId = healthDetail?.source_id;
    if (!sourceId) return;
    const source = sources.find((item) => item.id === sourceId) || healthDetail;
    handleRefreshStatus(source);
  };

  const handleStartNow = async (source: any) => {
    setStartingId(source.id);
    try {
      const result = await startVideoSourceNow(source.id);
      message.success(result?.message || tr("已加入优先启动队列"));
      await loadSources({ silent: true });
    } catch (error) {
      const detail = (error as any)?.response?.data?.error;
      message.error(detail || tr("启动请求失败"));
    } finally {
      setStartingId(null);
    }
  };

  const statusChips: Array<{ key: StatusFilter; label: string; count: number; tone?: string }> = [
    { key: 'ALL', label: tr("全部"), count: statusCounts.ALL },
    { key: 'RUNNING', label: tr("检测中"), count: statusCounts.RUNNING, tone: 'success' },
    { key: 'STARTING', label: tr("启动中"), count: statusCounts.STARTING, tone: 'info' },
    { key: 'ERROR', label: tr("异常"), count: statusCounts.ERROR, tone: 'danger' },
    { key: 'STOPPED', label: tr("等待中"), count: statusCounts.STOPPED, tone: 'muted' },
  ];

  return (
    <div className="video-sources-page">
      <PageHeader
        icon={<VideoCameraOutlined />}
        eyebrow="VIDEO INPUTS"
        title={tr("视频源管理")}
        subtitle={tr("接入、预览并维护视频分析通道")}
        count={sources.length}
        countLabel={tr("个视频源")}
        extra={
          <Space size={10} wrap>
            <Button
              icon={<ScanOutlined />}
              onClick={() => setOnvifVisible(true)}
            >
              {tr("ONVIF 扫描")}
            </Button>
            <Button
              icon={<CloudDownloadOutlined />}
              onClick={handleOpenImport}
            >
              {tr("批量导入")}
            </Button>
            <Button
              variant="solid"
              icon={<PlusOutlined />}
              onClick={handleCreate}
            >
              {tr("添加视频源")}
            </Button>
          </Space>
        }
      />

      <div className="video-sources-status-strip" role="group" aria-label={tr("按状态筛选")}>
        {statusChips.map((chip) => {
          const isActive = statusFilter === chip.key;
          return (
            <button
              key={chip.key}
              type="button"
              aria-pressed={isActive}
              className={`status-filter-chip ${chip.tone ? `status-filter-chip--${chip.tone}` : ''} ${isActive ? 'is-active' : ''}`}
              onClick={() => setStatusFilter(chip.key)}
            >
              <span>{chip.label}</span>
              <strong>{chip.count}</strong>
            </button>
          );
        })}
      </div>

      <AppToolbar
        className="video-sources-toolbar"
        summary={
          hasActiveFilters
            ? trf("显示 __VAR0__ / __VAR1__ 个视频源", [filteredSources.length, sources.length])
            : trf("共 __VAR0__ 个视频源", [sources.length])
        }
        actions={
          <Space size={8}>
            {hasActiveFilters ? (
              <Button variant="text" onClick={clearFilters}>
                {tr("清空筛选")}
              </Button>
            ) : null}
            <Button
              icon={<SyncOutlined spin={refreshing} />}
              loading={refreshing}
              onClick={() => loadSources()}
            >
              {tr("刷新")}
            </Button>
          </Space>
        }
      >
        <div className="video-sources-toolbar__controls">
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder={tr("搜索通道名称、编码或地址")}
            aria-label={tr("搜索视频源")}
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
            className="video-sources-toolbar__search"
          />
          <Select
            aria-label={tr("按协议类型筛选")}
            value={typeFilter}
            onChange={setTypeFilter}
            className="video-sources-toolbar__select"
            options={[
              { value: 'all', label: tr("全部协议") },
              { value: 'rtsp', label: 'RTSP' },
              { value: 'v4l2', label: tr("本地设备") },
              { value: 'http_flv', label: 'HTTP-FLV' },
              { value: 'hls', label: 'HLS' },
              { value: 'file', label: tr("本地文件") },
            ]}
          />
          <Select
            aria-label={tr("按启用状态筛选")}
            value={enabledFilter}
            onChange={setEnabledFilter}
            className="video-sources-toolbar__select"
            options={[
              { value: 'all', label: tr("全部启用状态") },
              { value: 'enabled', label: tr("仅已启用") },
              { value: 'disabled', label: tr("仅已禁用") },
            ]}
          />
        </div>
      </AppToolbar>

      <SourceTable
        sources={filteredSources}
        totalCount={sources.length}
        hasActiveFilters={hasActiveFilters}
        onClearFilters={clearFilters}
        onCreate={handleCreate}
        loading={loading}
        onEdit={handleEdit}
        onDelete={handleDelete}
        onPreview={handlePreview}
        onLivePreview={handleLivePreview}
        webrtcEnabled={!!previewConfig?.webrtc_enabled}
        onRefreshStatus={handleRefreshStatus}
        refreshingId={refreshingId}
        onStartNow={handleStartNow}
        startingId={startingId}
        onToggleEnabled={handleToggleEnabled}
        togglingId={togglingId}
        onViewAlerts={(source) => history.push(`/alerts?task_id=${source.id}`)}
      />

      <SourceForm
        visible={modalVisible}
        editingSource={editingSource}
        onCancel={() => setModalVisible(false)}
        onSubmit={handleSubmit}
      />

      <AppModal
        kind="form"
        open={switchDecisionVisible}
        title={tr("流地址已变化")}
        description={tr("请选择视频源何时使用新地址")}
        size="sm"
        onCancel={() => finishStreamSwitchDecision()}
        maskClosable={false}
        footer={[
          <Button
            key="back"
            onClick={() => finishStreamSwitchDecision()}
          >
            {tr("返回修改")}
          </Button>,
          <Button
            key="deferred"
            onClick={() => finishStreamSwitchDecision(false)}
          >
            {tr("当前流失效后切换")}
          </Button>,
          <Button
            key="immediate"
            variant="solid"
            onClick={() => finishStreamSwitchDecision(true)}
          >
            {tr("立即切换")}
          </Button>,
        ]}
      >
        <p style={{ marginBottom: 8 }}>
          {tr("立即切换会让运行中的解码进程重启并读取新地址；视频源未运行时，下次启动会直接使用新地址。")}
        </p>
        <p style={{ marginBottom: 0, color: 'var(--app-text-secondary)' }}>
          {tr("选择“当前流失效后切换”后，当前地址有效时继续使用；发生断流、无帧或接流失败时再启用新地址。")}
        </p>
      </AppModal>

      <ImportSourcesModal
        visible={importVisible}
        onCancel={() => setImportVisible(false)}
        onImported={() => loadSources({ silent: true })}
      />

      <OnvifScanModal
        visible={onvifVisible}
        onCancel={() => setOnvifVisible(false)}
        onImported={() => loadSources({ silent: true })}
      />

      <DetectionFrameModal
        open={previewVisible}
        sourceCode={previewSource?.source_code}
        name={previewSource?.name}
        onClose={() => setPreviewVisible(false)}
      />

      <WebRtcPreviewModal
        open={livePreviewVisible}
        source={livePreviewSource}
        previewConfig={previewConfig}
        onClose={() => setLivePreviewVisible(false)}
      />

      <SourceHealthModal
        open={healthModalVisible}
        detail={healthDetail}
        onClose={() => setHealthModalVisible(false)}
        onRetry={handleRetryHealth}
        retrying={refreshingId === healthDetail?.source_id}
      />
    </div>
  );
}
