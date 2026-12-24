import { tr, trf } from '@/i18n/tr';
import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { Input, Select, Space, message } from 'antd';
import Button from '@/components/common/AppButton';
import { useLocation, useNavigate } from '@umijs/max';
import {
  ExperimentOutlined,
  BulbOutlined,
  SearchOutlined,
  SyncOutlined,
} from '@ant-design/icons';
import {
  getAlgorithms,
  deleteAlgorithm,
  getReIdModelBundles,
  type ReIdModelBundle,
} from '@/services/api';
import { AppToolbar, PageHeader, useAppConfirm } from '@/components/common';
import AlgorithmTable from './components/AlgorithmTable';
import TestModal from './components/TestModal';
import type { Algorithm } from './components/AlgorithmTable';
import './index.css';

const parseAlgorithmsStateFromSearch = (search: string) => {
  const query = new URLSearchParams(search);
  return {
    searchText: query.get('q') || '',
    typeFilter: query.get('type') || 'all',
  };
};

const buildAlgorithmsSearch = (searchText: string, typeFilter: string) => {
  const params = new URLSearchParams();
  if (searchText.trim()) params.set('q', searchText.trim());
  if (typeFilter !== 'all') params.set('type', typeFilter);
  return params.toString() ? `?${params.toString()}` : '';
};

export default function Algorithms() {
  const navigate = useNavigate();
  const location = useLocation();
  const initialState = useMemo(() => parseAlgorithmsStateFromSearch(location.search), []);
  const lastSyncedSearchRef = useRef(location.search);

  const [algorithms, setAlgorithms] = useState<Algorithm[]>([]);
  const [reidBundles, setReIdBundles] = useState<ReIdModelBundle[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [searchText, setSearchText] = useState(initialState.searchText);
  const [typeFilter, setTypeFilter] = useState<string>(initialState.typeFilter);
  const [testModalVisible, setTestModalVisible] = useState(false);
  const [testingAlgorithm, setTestingAlgorithm] = useState<Algorithm | null>(null);
  const confirmAction = useAppConfirm();

  useEffect(() => {
    if (location.search === lastSyncedSearchRef.current) return;
    const next = parseAlgorithmsStateFromSearch(location.search);
    const canonical = buildAlgorithmsSearch(next.searchText, next.typeFilter);
    lastSyncedSearchRef.current = canonical;
    setSearchText(next.searchText);
    setTypeFilter(next.typeFilter);
    if (canonical !== location.search) {
      navigate(`${location.pathname}${canonical}`, { replace: true });
    }
  }, [location.pathname, location.search, navigate]);

  useEffect(() => {
    const nextSearch = buildAlgorithmsSearch(searchText, typeFilter);
    if (nextSearch !== lastSyncedSearchRef.current) {
      lastSyncedSearchRef.current = nextSearch;
      navigate(`${location.pathname}${nextSearch}`, { replace: true });
    }
  }, [searchText, typeFilter, location.pathname, navigate]);

  const loadAlgorithms = useCallback(async (options?: { silent?: boolean }) => {
    const silent = Boolean(options?.silent);
    if (!silent) setRefreshing(true);
    try {
      const data = await getAlgorithms();
      setAlgorithms(data || []);
    } catch {
      if (!silent) message.error(tr("加载算法列表失败"));
    } finally {
      setLoading(false);
      if (!silent) setRefreshing(false);
    }
  }, []);

  const loadReIdBundles = useCallback(async () => {
    try {
      const data = await getReIdModelBundles();
      setReIdBundles(data?.bundles || []);
    } catch {
      setReIdBundles([]);
    }
  }, []);

  useEffect(() => {
    loadAlgorithms();
    loadReIdBundles();
  }, [loadAlgorithms, loadReIdBundles]);

  const filteredAlgorithms = useMemo(() => {
    const query = searchText.trim().toLowerCase();
    return algorithms.filter((item) => {
      const normalizedType = item.algorithm_type || 'script';
      if (typeFilter !== 'all') {
        if (typeFilter === 'script') {
          if (normalizedType === 'cascade' || normalizedType === 'vl' || normalizedType === 'ocr') {
            return false;
          }
        } else if (normalizedType !== typeFilter) {
          return false;
        }
      }
      if (query) {
        const haystack = [item.name, item.script_path, item.label_name, item.algorithm_type]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        if (!haystack.includes(query)) return false;
      }
      return true;
    });
  }, [algorithms, searchText, typeFilter]);

  const hasActiveFilters = Boolean(searchText.trim() || typeFilter !== 'all');
  const clearFilters = () => {
    setSearchText('');
    setTypeFilter('all');
  };

  const handleEdit = (algorithm: Algorithm) => {
    navigate(`/algorithms/wizard?edit=${algorithm.id}`);
  };

  const handleDelete = (id: number) => {
    const algorithm = algorithms.find((item) => item.id === id);
    confirmAction({
      title: tr("删除算法"),
      objectName: algorithm?.name || trf("算法 #__VAR0__", [id]),
      description: tr("删除后，工作流将无法再选择该算法。"),
      onConfirm: async () => {
        try {
          await deleteAlgorithm(id);
          message.success(tr("算法删除成功"));
          loadAlgorithms({ silent: true });
        } catch {
          message.error(tr("删除失败"));
        }
      },
    });
  };

  const handleTest = (algorithm: Algorithm) => {
    setTestingAlgorithm(algorithm);
    setTestModalVisible(true);
  };

  const handleOpenWizard = () => {
    navigate('/algorithms/wizard');
  };

  return (
    <div className="algorithms-page">
      <PageHeader
        icon={<ExperimentOutlined />}
        eyebrow="ANALYSIS ENGINE"
        title={tr("算法管理")}
        subtitle={tr("配置并验证视频分析算法")}
        count={algorithms.length}
        countLabel={tr("个算法")}
        extra={
          <Button
            variant="solid"
            icon={<BulbOutlined />}
            onClick={handleOpenWizard}
          >
            {tr("配置向导")}
          </Button>
        }
      />

      <AppToolbar
        className="algorithms-toolbar"
        summary={
          hasActiveFilters
            ? trf("显示 __VAR0__ / __VAR1__ 个算法", [filteredAlgorithms.length, algorithms.length])
            : trf("共 __VAR0__ 个算法", [algorithms.length])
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
              onClick={() => loadAlgorithms()}
            >
              {tr("刷新")}
            </Button>
          </Space>
        }
      >
        <Space size={10} wrap>
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder={tr("搜索算法名称、标签或脚本路径")}
            aria-label={tr("搜索算法")}
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
            style={{ width: 260 }}
          />
          <Select
            aria-label={tr("按算法类型筛选")}
            value={typeFilter}
            onChange={setTypeFilter}
            style={{ width: 156 }}
            options={[
              { value: 'all', label: tr("全部类型") },
              { value: 'script', label: tr("脚本算法") },
              { value: 'cascade', label: tr("组合检测") },
              { value: 'vl', label: tr("VL 算法") },
              { value: 'ocr', label: tr("OCR 算法") },
            ]}
          />
        </Space>
      </AppToolbar>

      <AlgorithmTable
        algorithms={filteredAlgorithms}
        reidBundles={reidBundles}
        loading={loading}
        hasActiveFilters={hasActiveFilters}
        onClearFilters={clearFilters}
        onOpenWizard={handleOpenWizard}
        onEdit={handleEdit}
        onDelete={handleDelete}
        onTest={handleTest}
      />

      <TestModal
        visible={testModalVisible}
        algorithm={testingAlgorithm}
        onCancel={() => setTestModalVisible(false)}
      />
    </div>
  );
}
