import React, { useState } from 'react';
import {
  KeyOutlined,
  LockOutlined,
  LogoutOutlined,
  SafetyCertificateOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { Form, Input, message } from 'antd';
import type { FormInstance } from 'antd';
import { history, useIntl, useModel } from '@umijs/max';
import { AppModal } from '@/components/common';
import Button from '@/components/common/AppButton';
import LanguageSwitch from '@/components/LanguageSwitch';
import PasswordStrengthIndicator from '@/components/PasswordStrengthIndicator';
import { SYSTEM_NAME_EN, SYSTEM_NAME_ZH } from '@/constants/branding';
import { changePassword } from '@/services/api';
import { clearAuthStorage, LOGIN_PATH } from '@/utils/auth';
import {
  evaluatePasswordStrength,
  passwordErrorMessageKey,
} from '@/utils/passwordPolicy';
import './ChangePasswordModal.css';

export interface ChangePasswordUser {
  id: number;
  username: string;
  role: string;
  must_change_password?: boolean;
  last_login?: string | null;
  password_changed_at?: string | null;
}

export interface ChangePasswordModalProps {
  open: boolean;
  onClose?: () => void;
  onSuccess?: (user: ChangePasswordUser) => void;
  forced?: boolean;
  user?: ChangePasswordUser | null;
}

function usePasswordErrorResolver() {
  const intl = useIntl();
  const t = (id: string) => intl.formatMessage({ id });

  return (payload?: { code?: string; error?: string; details?: Array<{ code?: string; message?: string }> }) => {
    const firstDetailCode = payload?.details?.[0]?.code;
    if (firstDetailCode) {
      return t(passwordErrorMessageKey(firstDetailCode));
    }
    if (payload?.code) {
      return t(passwordErrorMessageKey(payload.code));
    }
    if (payload?.error && intl.locale === 'zh-CN') {
      return payload.error;
    }
    return t('password.changeFailed');
  };
}

interface ChangePasswordFormValues {
  current_password: string;
  new_password: string;
  confirm_password: string;
}

const ChangePasswordFormBody: React.FC<{
  form: FormInstance<ChangePasswordFormValues>;
  username?: string;
  onFinish: (values: ChangePasswordFormValues) => Promise<void>;
}> = ({ form, username, onFinish }) => {
  const intl = useIntl();
  const t = (id: string) => intl.formatMessage({ id });
  const currentPasswordValue = Form.useWatch('current_password', form) || '';
  const newPasswordValue = Form.useWatch('new_password', form) || '';

  return (
    <Form
      form={form}
      layout="vertical"
      requiredMark={false}
      onFinish={onFinish}
      className="change-password-form"
    >
      <Form.Item
        name="current_password"
        label={t('password.currentLabel')}
        rules={[{ required: true, message: t('password.currentRequired') }]}
      >
        <Input.Password
          autoComplete="current-password"
          prefix={<LockOutlined className="change-password-form__icon" />}
          placeholder={t('password.currentPlaceholder')}
        />
      </Form.Item>

      <Form.Item
        name="new_password"
        label={t('password.newLabel')}
        dependencies={['current_password']}
        rules={[
          { required: true, message: t('password.newRequired') },
          ({ getFieldValue }) => ({
            validator(_, value) {
              if (!value) return Promise.resolve();
              const result = evaluatePasswordStrength(value, {
                username,
                currentPassword: getFieldValue('current_password') || '',
              });
              if (result.valid) {
                return Promise.resolve();
              }
              return Promise.reject(new Error(t(passwordErrorMessageKey(result.firstErrorCode))));
            },
          }),
        ]}
      >
        <Input.Password
          autoComplete="new-password"
          prefix={<KeyOutlined className="change-password-form__icon" />}
          placeholder={t('password.newPlaceholder')}
        />
      </Form.Item>

      <PasswordStrengthIndicator
        password={newPasswordValue}
        username={username}
        currentPassword={currentPasswordValue}
        showCurrentDiffRule
      />

      <Form.Item
        name="confirm_password"
        label={t('password.confirmLabel')}
        dependencies={['new_password']}
        className="change-password-form__confirm"
        rules={[
          { required: true, message: t('password.confirmRequired') },
          ({ getFieldValue }) => ({
            validator(_, value) {
              if (!value || getFieldValue('new_password') === value) {
                return Promise.resolve();
              }
              return Promise.reject(new Error(t('password.err.confirmMismatch')));
            },
          }),
        ]}
      >
        <Input.Password
          autoComplete="new-password"
          prefix={<SafetyCertificateOutlined className="change-password-form__icon" />}
          placeholder={t('password.confirmPlaceholder')}
        />
      </Form.Item>
    </Form>
  );
};

export const ChangePasswordModal: React.FC<ChangePasswordModalProps> = ({
  open,
  onClose,
  onSuccess,
  user,
}) => {
  const intl = useIntl();
  const t = (id: string) => intl.formatMessage({ id });
  const { initialState, setInitialState } = useModel('@@initialState');
  const [form] = Form.useForm<ChangePasswordFormValues>();
  const [submitting, setSubmitting] = useState(false);
  const resolvePasswordError = usePasswordErrorResolver();

  const currentUser = user || (initialState?.currentUser as ChangePasswordUser | null);

  const handleClose = () => {
    if (submitting) return;
    form.resetFields();
    onClose?.();
  };

  const handleSubmit = async (values: {
    current_password: string;
    new_password: string;
    confirm_password: string;
  }) => {
    setSubmitting(true);
    try {
      const data = await changePassword(values);
      if (data?.success) {
        if (data.token) {
          localStorage.setItem('token', data.token);
        }
        if (data.user) {
          localStorage.setItem('user', JSON.stringify(data.user));
          await setInitialState((state) => ({ ...state, currentUser: data.user }));
        }
        message.success(t('password.changeSuccess'));
        form.resetFields();
        onSuccess?.(data.user);
        onClose?.();
      } else {
        message.error(resolvePasswordError(data));
      }
    } catch (error: any) {
      const payload = error?.data || error?.response?.data;
      message.error(resolvePasswordError(payload));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AppModal
      kind="form"
      size="sm"
      open={open}
      title={t('password.modalTitle')}
      description={t('password.modalDescription')}
      onCancel={handleClose}
      closable={!submitting}
      keyboard={!submitting}
      destroyOnClose
      footer={[
        <Button key="cancel" disabled={submitting} onClick={handleClose}>
          {t('password.cancel')}
        </Button>,
        <Button
          key="submit"
          variant="solid"
          loading={submitting}
          disabled={submitting}
          onClick={() => form.submit()}
        >
          {t('password.saveAction')}
        </Button>,
      ]}
    >
      <ChangePasswordFormBody
        form={form}
        username={currentUser?.username}
        onFinish={handleSubmit}
      />
    </AppModal>
  );
};

export const ForcePasswordChangeGate: React.FC<{
  user: ChangePasswordUser;
  onCompleted?: (user: ChangePasswordUser) => void;
}> = ({ user, onCompleted }) => {
  const intl = useIntl();
  const t = (id: string) => intl.formatMessage({ id });
  const { setInitialState } = useModel('@@initialState');
  const [form] = Form.useForm<ChangePasswordFormValues>();
  const [submitting, setSubmitting] = useState(false);
  const resolvePasswordError = usePasswordErrorResolver();

  const handleLogout = async () => {
    clearAuthStorage();
    await setInitialState((state) => ({ ...state, currentUser: null }));
    message.success(t('app.logoutSuccess'));
    history.replace(LOGIN_PATH);
  };

  const handleSubmit = async (values: {
    current_password: string;
    new_password: string;
    confirm_password: string;
  }) => {
    setSubmitting(true);
    try {
      const data = await changePassword(values);
      if (data?.success) {
        if (data.token) {
          localStorage.setItem('token', data.token);
        }
        if (data.user) {
          localStorage.setItem('user', JSON.stringify(data.user));
          await setInitialState((state) => ({ ...state, currentUser: data.user }));
        }
        message.success(t('password.firstLoginSuccess'));
        form.resetFields();
        onCompleted?.(data.user);
      } else {
        message.error(resolvePasswordError(data));
      }
    } catch (error: any) {
      const payload = error?.data || error?.response?.data;
      message.error(resolvePasswordError(payload));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="force-password-gate" aria-labelledby="force-password-title">
      <div className="force-password-gate__topbar">
        <span className="force-password-gate__brand">
          {intl.locale === 'en-US' ? SYSTEM_NAME_EN : SYSTEM_NAME_ZH}
        </span>
        <div className="force-password-gate__tools">
          <LanguageSwitch className="force-password-gate__lang" />
          <Button
            variant="outline"
            icon={<LogoutOutlined />}
            onClick={handleLogout}
            disabled={submitting}
          >
            {t('nav.logout')}
          </Button>
        </div>
      </div>

      <section className="force-password-gate__card">
        <div className="force-password-gate__signal" aria-hidden="true" />

        <header className="force-password-gate__header">
          <span className="force-password-gate__eyebrow">FIRST-LOGIN SECURITY</span>
          <h1 id="force-password-title">{t('password.firstLoginTitle')}</h1>
          <p>{t('password.firstLoginDescription')}</p>
        </header>

        <div className="force-password-gate__account">
          <span className="force-password-gate__account-icon" aria-hidden="true">
            <UserOutlined />
          </span>
          <div className="force-password-gate__account-meta">
            <span>{t('nav.currentUser')}</span>
            <strong>{user.username}</strong>
          </div>
        </div>

        <ChangePasswordFormBody
          form={form}
          username={user.username}
          onFinish={handleSubmit}
        />

        <div className="force-password-gate__actions">
          <Button
            variant="solid"
            block
            size="large"
            loading={submitting}
            disabled={submitting}
            onClick={() => form.submit()}
          >
            {t('password.firstLoginSubmit')}
          </Button>
        </div>
      </section>
    </main>
  );
};

export default ChangePasswordModal;
