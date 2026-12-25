import { getDateLocale, tr, trf } from '@/i18n/tr';
import { DeleteOutlined, EditOutlined, PlusOutlined, TeamOutlined, UnlockOutlined } from '@ant-design/icons';
import { Form, Input, message, Select, Space, Switch, Table, Tag, Tooltip } from 'antd';
import { useIntl } from '@umijs/max';
import Button from '@/components/common/AppButton';
import { useEffect, useState } from 'react';
import { getUsers, createUser, updateUser, deleteUser, unlockUser } from '@/services/api';
import { AppEmptyState, AppModal, PageHeader, StatusBadge, useAppConfirm } from '@/components/common';
import PasswordStrengthIndicator from '@/components/PasswordStrengthIndicator';
import { evaluatePasswordStrength, passwordErrorMessageKey } from '@/utils/passwordPolicy';
import './index.css';

interface User {
  id: number;
  username: string;
  role: string;
  enabled: boolean;
  must_change_password?: boolean;
  locked?: boolean;
  locked_until?: string | null;
  lock_remaining_seconds?: number;
  failed_login_attempts?: number;
  created_at: string;
  last_login: string | null;
}

export default function Users() {
  const intl = useIntl();
  const [users, setUsers] = useState<User[]>([]);
  const [loading, setLoading] = useState(false);
  const [modalVisible, setModalVisible] = useState(false);
  const [editingUser, setEditingUser] = useState<User | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm();
  const confirmAction = useAppConfirm();
  const currentUserStr = localStorage.getItem('user');
  const currentUser = currentUserStr ? JSON.parse(currentUserStr) : null;
  const isEditingSelf = Boolean(editingUser && currentUser && editingUser.id === currentUser.id);

  const watchedUsername = Form.useWatch('username', form) || editingUser?.username || '';
  const watchedPassword = Form.useWatch('password', form) || '';

  const fetchUsers = async () => {
    setLoading(true);
    try {
      const data = await getUsers();
      if (data.success) {
        setUsers(data.users);
      }
    } catch (error) {
      message.error(tr("获取用户列表失败"));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchUsers();
  }, []);

  const handleAdd = () => {
    setEditingUser(null);
    form.resetFields();
    form.setFieldsValue({ role: 'user', must_change_password: true });
    setModalVisible(true);
  };

  const handleEdit = (user: User) => {
    setEditingUser(user);
    form.resetFields();
    form.setFieldsValue({
      username: user.username,
      role: user.role,
      enabled: user.enabled,
      must_change_password: Boolean(user.must_change_password),
    });
    setModalVisible(true);
  };

  const handleUnlock = async (user: User) => {
    try {
      const data = await unlockUser(user.id);
      if (data.success) {
        message.success(trf("已解锁账号 __VAR0__", [user.username]));
        fetchUsers();
      } else {
        message.error(data.error || tr("解锁账号失败"));
      }
    } catch {
      message.error(tr("解锁账号失败"));
    }
  };

  const handleDelete = (id: number) => {
    const user = users.find((item) => item.id === id);
    confirmAction({
      title: tr("删除用户"),
      objectName: user?.username || trf("用户 #__VAR0__", [id]),
      description: tr("删除后，该账号将无法登录系统。"),
      onConfirm: async () => {
        try {
          const data = await deleteUser(id);
          if (data.success) {
            message.success(tr("删除成功"));
            fetchUsers();
          } else {
            message.error(data.error);
          }
        } catch (error) {
          message.error(tr("删除失败"));
        }
      },
    });
  };

  const resolveApiError = (payload: any, fallback: string) => {
    const detailCode = payload?.details?.[0]?.code;
    if (detailCode) {
      return intl.formatMessage({ id: passwordErrorMessageKey(detailCode) });
    }
    if (payload?.code === 'WEAK_PASSWORD') {
      return intl.formatMessage({ id: passwordErrorMessageKey('WEAK_PASSWORD') });
    }
    return payload?.error || fallback;
  };

  const handleSubmit = async (values: any) => {
    setSubmitting(true);
    try {
      const payload = { ...values };
      if (editingUser && !payload.password) {
        delete payload.password;
      }
      const data = editingUser
        ? await updateUser(editingUser.id, payload)
        : await createUser(payload);

      if (data.success) {
        message.success(editingUser ? tr("更新成功") : tr("创建成功"));
        setModalVisible(false);
        fetchUsers();
      } else {
        message.error(resolveApiError(data, editingUser ? tr("更新失败") : tr("创建失败")));
      }
    } catch (error: any) {
      const payload = error?.data || error?.response?.data;
      message.error(resolveApiError(payload, editingUser ? tr("更新失败") : tr("创建失败")));
    } finally {
      setSubmitting(false);
    }
  };

  const passwordValidator = (_: any, value?: string) => {
    if (!value) {
      return Promise.resolve();
    }
    const result = evaluatePasswordStrength(value, { username: watchedUsername });
    if (result.valid) {
      return Promise.resolve();
    }
    return Promise.reject(
      new Error(intl.formatMessage({ id: passwordErrorMessageKey(result.firstErrorCode) })),
    );
  };

  const columns = [
    { title: 'ID', dataIndex: 'id', width: 80 },
    { title: tr("用户名"), dataIndex: 'username' },
    {
      title: tr("角色"),
      dataIndex: 'role',
      render: (role: string) => (role === 'admin' ? tr("管理员") : tr("普通操作员")),
    },
    {
      title: tr("状态"),
      dataIndex: 'enabled',
      render: (enabled: boolean, record: User) => (
        <Space size={6} wrap>
          <StatusBadge
            status={enabled ? 'ENABLED' : 'DISABLED'}
            size="small"
            text={enabled ? tr("已启用") : tr("已禁用")}
          />
          {record.locked ? (
            <Tooltip
              title={
                record.locked_until
                  ? trf("锁定至 __VAR0__", [new Date(record.locked_until).toLocaleString(getDateLocale())])
                  : tr("连续登录失败触发临时锁定")
              }
            >
              <Tag color="error">{tr("已锁定")}</Tag>
            </Tooltip>
          ) : null}
          {record.must_change_password ? (
            <Tag color="warning">{tr("待首次改密")}</Tag>
          ) : null}
        </Space>
      ),
    },
    {
      title: tr("最后登录"),
      dataIndex: 'last_login',
      render: (time: string | null) => time ? new Date(time).toLocaleString(getDateLocale()) : '-',
    },
    {
      title: tr("操作"),
      width: 210,
      render: (_: any, record: User) => (
        <Space>
          {record.locked ? (
            <Button
              type="link"
              icon={<UnlockOutlined />}
              onClick={() => handleUnlock(record)}
            >
              {tr("解锁")}
            </Button>
          ) : null}
          <Button
            type="link"
            icon={<EditOutlined />}
            onClick={() => handleEdit(record)}
          >
            {tr("编辑")}
          </Button>
          <Button
            type="link"
            danger
            icon={<DeleteOutlined />}
            onClick={() => handleDelete(record.id)}
          >
            {tr("删除")}
          </Button>
        </Space>
      ),
    },
  ];

  return (
    <div className="users-page">
      <PageHeader
        icon={<TeamOutlined />}
        eyebrow="ACCESS CONTROL"
        title={tr("用户管理")}
        subtitle={tr("维护系统账号、权限与启用状态")}
        count={users.length}
        countLabel={tr("位用户")}
        extra={(
          <Button
            variant="solid"
            icon={<PlusOutlined />}
            onClick={handleAdd}
          >
            {tr("新增用户")}
          </Button>
        )}
      />

      <Table
        columns={columns}
        dataSource={users}
        rowKey="id"
        loading={loading}
        scroll={{ x: 680 }}
        locale={{
          emptyText: (
            <AppEmptyState
              compact
              title={tr("暂无用户")}
              description={tr("点击「新增用户」创建系统登录账号。")}
            />
          ),
        }}
      />

      <AppModal
        kind="form"
        title={editingUser ? tr("编辑用户") : tr("新增用户")}
        description={editingUser ? trf("更新 __VAR0__ 的账号信息", [editingUser.username]) : tr("创建新的系统登录账号")}
        open={modalVisible}
        onCancel={() => {
          setModalVisible(false);
          form.resetFields();
        }}
        size="sm"
        closable={!submitting}
        keyboard={!submitting}
        footer={[
          <Button
            key="cancel"
            disabled={submitting}
            onClick={() => {
              setModalVisible(false);
              form.resetFields();
            }}
          >
            {tr("取消")}
          </Button>,
          <Button
            key="submit"
            variant="solid"
            loading={submitting}
            disabled={submitting}
            onClick={() => form.submit()}
          >
            {editingUser ? tr("保存用户") : tr("创建用户")}
          </Button>,
        ]}
      >
        <Form form={form} onFinish={handleSubmit} layout="vertical">
          <Form.Item
            name="username"
            label={tr("用户名")}
            rules={[{ required: true, message: tr("请输入用户名") }]}
          >
            <Input disabled={!!editingUser} />
          </Form.Item>
          {!editingUser && (
            <Form.Item
              name="password"
              label={tr("初始密码")}
              rules={[
                { required: true, message: tr("请输入密码") },
                { validator: passwordValidator },
              ]}
            >
              <Input.Password autoComplete="new-password" />
            </Form.Item>
          )}
          {editingUser && (
            <Form.Item
              name="password"
              label={tr("新密码（留空不修改）")}
              rules={[{ validator: passwordValidator }]}
            >
              <Input.Password
                autoComplete="new-password"
                onChange={(e) => {
                  if (!isEditingSelf && e.target.value && !form.isFieldTouched('must_change_password')) {
                    form.setFieldValue('must_change_password', true);
                  }
                }}
              />
            </Form.Item>
          )}
          {(!editingUser || watchedPassword.length > 0) && (
            <div style={{ marginTop: -8, marginBottom: 16 }}>
              <PasswordStrengthIndicator
                password={watchedPassword}
                username={watchedUsername}
              />
            </div>
          )}
          {!isEditingSelf && (
            <Form.Item
              name="must_change_password"
              label={tr("下次登录强制修改密码")}
              valuePropName="checked"
              initialValue={true}
              extra={tr("开启后，该账号下次登录须先自行设置新密码。")}
            >
              <Switch />
            </Form.Item>
          )}
          <Form.Item
            name="role"
            label={tr("角色")}
            rules={[{ required: true }]}
            initialValue="user"
          >
            <Select>
              <Select.Option value="user">{tr("普通操作员")}</Select.Option>
              <Select.Option value="admin">{tr("管理员")}</Select.Option>
            </Select>
          </Form.Item>
          {editingUser && (
            <Form.Item name="enabled" label={tr("启用")} valuePropName="checked" initialValue={true}>
              <Switch />
            </Form.Item>
          )}
        </Form>
      </AppModal>
    </div>
  );
}
