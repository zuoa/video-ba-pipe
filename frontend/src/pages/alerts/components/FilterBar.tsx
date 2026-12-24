import { tr } from '@/i18n/tr';
import React, { useMemo } from 'react';
import { Select, Space, Tag, DatePicker } from 'antd';
import dayjs from 'dayjs';
import Button from '@/components/common/AppButton';
import AppToolbar from '@/components/common/AppToolbar';
import {
  SyncOutlined,
  CloseCircleOutlined,
  CalendarOutlined,
  ApartmentOutlined,
  VideoCameraOutlined,
  BugOutlined,
  ExportOutlined,
  AppstoreOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons';
import type { RangePickerProps } from 'antd/es/date-picker';
import { Task, Workflow } from '../types';

const { RangePicker } = DatePicker;

export type AlertViewMode = 'grid' | 'list';

interface FilterBarProps {
  tasks: Task[];
  workflows: Workflow[];
  workflowTemplates: Workflow[];
  alertTypes: string[];
  selectedTask?: string;
  selectedWorkflow?: string;
  selectedSourceTemplate?: string;
  selectedAlertType?: string;
  selectedTimeRange?: string;
  customTimeRange?: { start: string; end: string };
  viewMode: AlertViewMode;
  onViewModeChange: (mode: AlertViewMode) => void;
  onTaskChange: (value: string) => void;
  onWorkflowChange: (value: string) => void;
  onSourceTemplateChange: (value: string) => void;
  onAlertTypeChange: (value: string) => void;
  onTimeRangeChange: (value: string, customRange?: { start: string; end: string }) => void;
  onClearAll: () => void;
  onRefresh: () => void;
  onExport?: () => void;
  loading?: boolean;
  exporting?: boolean;
  exportDisabled?: boolean;
}

const FilterBar: React.FC<FilterBarProps> = ({
  tasks,
  workflows,
  workflowTemplates,
  alertTypes,
  selectedTask,
  selectedWorkflow,
  selectedSourceTemplate,
  selectedAlertType,
  selectedTimeRange,
  customTimeRange,
  viewMode,
  onViewModeChange,
  onTaskChange,
  onWorkflowChange,
  onSourceTemplateChange,
  onAlertTypeChange,
  onTimeRangeChange,
  onClearAll,
  onRefresh,
  onExport,
  loading = false,
  exporting = false,
  exportDisabled = false,
}) => {
  const controlledDateRange = useMemo<RangePickerProps['value']>(() => {
    if (selectedTimeRange !== 'custom' || !customTimeRange?.start || !customTimeRange?.end) {
      return null;
    }
    const start = dayjs(customTimeRange.start);
    const end = dayjs(customTimeRange.end);
    if (!start.isValid() || !end.isValid()) return null;
    return [start, end];
  }, [selectedTimeRange, customTimeRange]);

  const timeRangeOptions = [
    { label: tr("最近1小时"), value: '1h' },
    { label: tr("最近24小时"), value: '24h' },
    { label: tr("最近7天"), value: '7d' },
    { label: tr("最近30天"), value: '30d' },
    { label: tr("自定义"), value: 'custom' },
  ];

  const handleDateRangeChange: RangePickerProps['onChange'] = (dates) => {
    if (dates && dates[0] && dates[1]) {
      onTimeRangeChange('custom', {
        start: dates[0].toISOString(),
        end: dates[1].toISOString(),
      });
    } else {
      onTimeRangeChange('');
    }
  };

  const getTaskLabel = () => {
    if (!selectedTask) return null;
    const task = tasks.find(t => t.id === parseInt(selectedTask, 10));
    return task?.name || selectedTask;
  };

  const getWorkflowLabel = () => {
    if (!selectedWorkflow) return null;
    const workflow = workflows.find(w => w.id === parseInt(selectedWorkflow, 10));
    return workflow?.name || selectedWorkflow;
  };

  const getSourceTemplateLabel = () => {
    if (!selectedSourceTemplate) return null;
    const template = workflowTemplates.find(
      workflow => workflow.id === parseInt(selectedSourceTemplate, 10),
    );
    return template?.name || selectedSourceTemplate;
  };

  const getTimeRangeLabel = () => {
    if (!selectedTimeRange) return null;
    if (selectedTimeRange === 'custom' && controlledDateRange?.[0] && controlledDateRange?.[1]) {
      return `${controlledDateRange[0].format('MM-DD HH:mm')} ~ ${controlledDateRange[1].format('MM-DD HH:mm')}`;
    }
    const option = timeRangeOptions.find(o => o.value === selectedTimeRange);
    return option?.label || selectedTimeRange;
  };

  const hasActiveFilters = Boolean(
    selectedTask
    || selectedWorkflow
    || selectedSourceTemplate
    || selectedAlertType
    || selectedTimeRange,
  );

  return (
    <div className="alerts-filter-stack">
      <AppToolbar
        className="alerts-filter-toolbar"
        actions={(
          <Space size={8} wrap>
            <div className="alerts-view-toggle" role="group" aria-label={tr("切换视图")}>
              <button
                type="button"
                className={`alerts-view-toggle__btn ${viewMode === 'grid' ? 'is-active' : ''}`}
                aria-pressed={viewMode === 'grid'}
                aria-label={tr("卡片视图")}
                onClick={() => onViewModeChange('grid')}
              >
                <AppstoreOutlined aria-hidden="true" />
              </button>
              <button
                type="button"
                className={`alerts-view-toggle__btn ${viewMode === 'list' ? 'is-active' : ''}`}
                aria-pressed={viewMode === 'list'}
                aria-label={tr("列表视图")}
                onClick={() => onViewModeChange('list')}
              >
                <UnorderedListOutlined aria-hidden="true" />
              </button>
            </div>
            {onExport ? (
              <Button
                variant="outline"
                tone="info"
                icon={<ExportOutlined />}
                onClick={onExport}
                loading={exporting}
                disabled={exportDisabled || exporting}
              >
                {tr("导出")}
              </Button>
            ) : null}
            <Button
              variant="outline"
              icon={<SyncOutlined spin={loading} />}
              onClick={onRefresh}
              loading={loading}
            >
              {tr("刷新")}
            </Button>
          </Space>
        )}
      >
        <Space size={10} wrap>
          <Select
            aria-label={tr("选择视频源")}
            showSearch
            optionFilterProp="label"
            placeholder={<span><VideoCameraOutlined /> {tr("选择视频源")}</span>}
            value={selectedTask}
            onChange={onTaskChange}
            allowClear
            style={{ width: 176 }}
            options={tasks.map(task => ({
              label: task.name,
              value: task.id.toString(),
            }))}
          />

          <Select
            aria-label={tr("选择流程编排")}
            showSearch
            optionFilterProp="label"
            placeholder={<span><ApartmentOutlined /> {tr("选择流程编排")}</span>}
            value={selectedWorkflow}
            onChange={onWorkflowChange}
            allowClear
            style={{ width: 176 }}
            options={workflows.map(workflow => ({
              label: workflow.name,
              value: workflow.id.toString(),
            }))}
          />

          <Select
            aria-label={tr("选择编排模板")}
            showSearch
            optionFilterProp="label"
            placeholder={<span><ApartmentOutlined /> {tr("选择编排模板")}</span>}
            value={selectedSourceTemplate}
            onChange={onSourceTemplateChange}
            allowClear
            style={{ width: 172 }}
            options={workflowTemplates.map(workflow => ({
              label: workflow.name,
              value: workflow.id.toString(),
            }))}
          />

          <Select
            aria-label={tr("告警类型")}
            placeholder={<span><BugOutlined /> {tr("告警类型")}</span>}
            value={selectedAlertType}
            onChange={onAlertTypeChange}
            allowClear
            style={{ width: 152 }}
            options={alertTypes.map(type => ({
              label: type,
              value: type,
            }))}
          />

          <Select
            aria-label={tr("时间范围")}
            placeholder={<span><CalendarOutlined /> {tr("时间范围")}</span>}
            value={selectedTimeRange}
            onChange={(value) => {
              onTimeRangeChange(value || '', value === 'custom' ? customTimeRange : undefined);
            }}
            allowClear
            style={{ width: 140 }}
            options={timeRangeOptions}
          />

          {selectedTimeRange === 'custom' && (
            <RangePicker
              showTime
              format="YYYY-MM-DD HH:mm:ss"
              value={controlledDateRange}
              onChange={handleDateRangeChange}
              style={{ width: 360 }}
            />
          )}
        </Space>
      </AppToolbar>

      {hasActiveFilters ? (
        <div className="alerts-active-filters" role="region" aria-label={tr("当前筛选条件")}>
          <span className="alerts-active-filters__label">{tr("当前筛选")}</span>
          <Space size={6} wrap>
            {selectedTask && (
              <Tag
                closable
                onClose={() => onTaskChange('')}
                closeIcon={<CloseCircleOutlined />}
                color="blue"
              >
                {tr("视频源:")} {getTaskLabel()}
              </Tag>
            )}
            {selectedWorkflow && (
              <Tag
                closable
                onClose={() => onWorkflowChange('')}
                closeIcon={<CloseCircleOutlined />}
                color="purple"
              >
                {tr("流程编排:")} {getWorkflowLabel()}
              </Tag>
            )}
            {selectedSourceTemplate && (
              <Tag
                closable
                onClose={() => onSourceTemplateChange('')}
                closeIcon={<CloseCircleOutlined />}
                color="geekblue"
              >
                {tr("编排模板:")} {getSourceTemplateLabel()}
              </Tag>
            )}
            {selectedAlertType && (
              <Tag
                closable
                onClose={() => onAlertTypeChange('')}
                closeIcon={<CloseCircleOutlined />}
                color="orange"
              >
                {tr("类型:")} {selectedAlertType}
              </Tag>
            )}
            {selectedTimeRange && (
              <Tag
                closable
                onClose={() => onTimeRangeChange('')}
                closeIcon={<CloseCircleOutlined />}
                color="green"
              >
                {tr("时间:")} {getTimeRangeLabel()}
              </Tag>
            )}
          </Space>
          <Button
            variant="text"
            tone="info"
            size="small"
            onClick={onClearAll}
            className="alerts-active-filters__clear"
          >
            {tr("清空全部筛选")}
          </Button>
        </div>
      ) : null}
    </div>
  );
};

export default FilterBar;
