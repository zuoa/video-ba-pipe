import { getDateLocale } from '@/i18n/tr';
import { tr, trf } from '@/i18n/tr';
import React, { useState } from 'react';
import { Table, Space, Input, message } from 'antd';
import Button from '@/components/common/AppButton';
import { AppEmptyState, AppToolbar, StatusBadge, useAppConfirm } from '@/components/common';
import {
  EditOutlined,
  DeleteOutlined,
  CodeOutlined,
  SearchOutlined,
  CloudUploadOutlined,
} from '@ant-design/icons';
import type { ChangeEvent } from 'react';
import { updateScript } from '@/services/api';
import './ScriptTable.css';

export interface ScriptTableProps {
  scripts: any[];
  totalCount: number;
  loading: boolean;
  searchText: string;
  onSearchChange: (value: string) => void;
  onEdit: (script: any) => void;
  onDelete: (scriptPath: string) => void;
  onUpdated: () => void;
}

const ScriptTable: React.FC<ScriptTableProps> = ({
  scripts,
  totalCount,
  loading,
  searchText,
  onSearchChange,
  onEdit,
  onDelete,
  onUpdated,
}) => {
  const [overwritingPath, setOverwritingPath] = useState<string | null>(null);
  const confirmAction = useAppConfirm();

  const handleSearchChange = (e: ChangeEvent<HTMLInputElement>) => {
    onSearchChange(e.target.value);
  };

  const formatLastModified = (timestamp: number) => {
    if (!timestamp) return '-';
    const date = new Date(timestamp * 1000);
    const now = new Date();
    const diffMs = now.getTime() - date.getTime();
    const diffMins = Math.floor(diffMs / 60000);
    const diffHours = Math.floor(diffMs / 3600000);
    const diffDays = Math.floor(diffMs / 86400000);

    if (diffMins < 1) return tr("刚刚");
    if (diffMins < 60) return trf("__VAR0__分钟前", [diffMins]);
    if (diffHours < 24) return trf("__VAR0__小时前", [diffHours]);
    if (diffDays < 7) return trf("__VAR0__天前", [diffDays]);
    return date.toLocaleDateString(getDateLocale());
  };

  const handleOverwriteUpload = (record: any) => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = '.py';
    input.onchange = (e) => {
      const file = (e.target as HTMLInputElement).files?.[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = (event) => {
        const content = String(event.target?.result ?? '');
        confirmAction({
          tone: 'danger',
          title: tr("覆盖已有脚本"),
          objectName: `${record.path} ← ${file.name}`,
          description: record.algorithm_id
            ? tr("该脚本正在被算法引用，覆盖后将替换原文件内容并影响后续推理执行。")
            : tr("覆盖后原脚本内容将无法恢复，请确认已做好备份。"),
          confirmText: tr("确认覆盖"),
          onConfirm: async () => {
            setOverwritingPath(record.path);
            try {
              await updateScript(record.path, { content });
              message.success(tr("脚本覆盖上传成功"));
              onUpdated();
            } catch (error: any) {
              message.error(error?.response?.data?.error || error?.message || tr("脚本上传失败"));
            } finally {
              setOverwritingPath(null);
            }
          },
        });
      };
      reader.readAsText(file);
    };
    input.click();
  };

  const columns = [
    {
      title: tr("脚本名称与路径"),
      dataIndex: 'name',
      key: 'name',
      width: 380,
      render: (name: string, record: any) => (
        <div className="name-cell">
          <CodeOutlined className="name-icon" aria-hidden="true" />
          <div className="name-info">
            <span className="name-text">{name || record.path}</span>
            {record.path ? (
              <code className="path-code">{record.path}</code>
            ) : null}
          </div>
        </div>
      ),
    },
    {
      title: tr("使用状态"),
      key: 'in_use',
      width: 120,
      render: (_: any, record: any) => (
        <StatusBadge
          status={record.algorithm_id ? 'ACTIVE' : 'STOPPED'}
          tone={record.algorithm_id ? 'success' : 'muted'}
          size="small"
          text={record.algorithm_id ? tr("在用") : tr("未使用")}
        />
      ),
    },
    {
      title: tr("最后修改"),
      dataIndex: 'modified_time',
      key: 'modified_time',
      width: 140,
      render: (timestamp: number) => (
        <span className="time-text">{formatLastModified(timestamp)}</span>
      ),
    },
    {
      title: tr("操作"),
      key: 'action',
      width: 240,
      render: (_: any, record: any) => (
        <Space size={6} wrap>
          <Button
            size="small"
            variant="text"
            tone="info"
            icon={<EditOutlined />}
            onClick={() => onEdit(record)}
          >
            {tr("编辑")}
          </Button>
          <Button
            size="small"
            variant="text"
            tone="neutral"
            icon={<CloudUploadOutlined />}
            loading={overwritingPath === record.path}
            onClick={() => handleOverwriteUpload(record)}
          >
            {tr("覆盖上传")}
          </Button>
          <Button
            size="small"
            variant="text"
            tone="danger"
            icon={<DeleteOutlined />}
            onClick={() => onDelete(record.path)}
          >
            {tr("删除")}
          </Button>
        </Space>
      ),
    },
  ];

  const hasSearch = Boolean(searchText.trim());

  return (
    <div className="script-table-wrapper">
      <AppToolbar
        className="search-bar"
        summary={
          hasSearch
            ? trf("显示 __VAR0__ / __VAR1__ 个脚本", [scripts.length, totalCount])
            : trf("共 __VAR0__ 个脚本", [totalCount])
        }
        actions={hasSearch ? (
          <Button variant="text" onClick={() => onSearchChange('')}>
            {tr("清空筛选")}
          </Button>
        ) : undefined}
      >
        <Input
          placeholder={tr("搜索脚本名称或路径...")}
          aria-label={tr("搜索脚本")}
          value={searchText}
          onChange={handleSearchChange}
          prefix={<SearchOutlined />}
          allowClear
          className="search-input"
        />
      </AppToolbar>

      <div className="table-container">
        <Table
          dataSource={scripts}
          columns={columns}
          rowKey="path"
          loading={loading}
          scroll={{ x: 780 }}
          pagination={scripts.length > 20 ? {
            pageSize: 20,
            showSizeChanger: true,
            showQuickJumper: true,
            showTotal: (total) => trf("共 __VAR0__ 条", [total]),
          } : false}
          className="script-table"
          locale={{
            emptyText: (
              <AppEmptyState
                compact
                image={<CodeOutlined className="script-empty-icon" />}
                title={hasSearch ? tr("没有匹配的脚本") : tr("暂无脚本")}
                description={hasSearch ? tr("调整搜索关键词或清空筛选后重试。") : tr("上传自定义 Python 算法脚本或从模板库创建。")}
                action={hasSearch ? <Button onClick={() => onSearchChange('')}>{tr("清空筛选")}</Button> : undefined}
              />
            ),
          }}
        />
      </div>
    </div>
  );
};

export default ScriptTable;
