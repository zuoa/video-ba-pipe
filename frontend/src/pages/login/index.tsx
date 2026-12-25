import {
  ArrowRightOutlined,
  CheckCircleFilled,
  LockOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  UserOutlined,
  VideoCameraOutlined,
} from '@ant-design/icons';
import { Form, Input, message } from 'antd';
import { history, useIntl, useModel } from '@umijs/max';
import { useCallback, useEffect, useState } from 'react';
import Button from '@/components/common/AppButton';
import { SYSTEM_NAME_EN, SYSTEM_NAME_ZH } from '@/constants/branding';
import { getLoginCaptcha, login } from '@/services/api';
import { resetSessionExpiredGuard, resolvePostLoginPath } from '@/utils/auth';
import LanguageSwitch from '@/components/LanguageSwitch';
import './index.css';

export default function Login() {
  const intl = useIntl();
  const { setInitialState } = useModel('@@initialState');
  const t = (id: string) => intl.formatMessage({ id });
  const [form] = Form.useForm();
  const [loading, setLoading] = useState(false);
  const [captchaId, setCaptchaId] = useState('');
  const [captchaImage, setCaptchaImage] = useState('');
  const [captchaLoading, setCaptchaLoading] = useState(false);

  const loadCaptcha = useCallback(async (clearInput = false) => {
    setCaptchaLoading(true);
    try {
      const data = await getLoginCaptcha();
      if (data?.success && data.captcha_id && data.image) {
        setCaptchaId(data.captcha_id);
        setCaptchaImage(data.image);
      } else {
        setCaptchaId('');
        setCaptchaImage('');
      }
    } catch {
      setCaptchaId('');
      setCaptchaImage('');
    } finally {
      if (clearInput) {
        form.setFieldValue('captcha_code', '');
      }
      setCaptchaLoading(false);
    }
  }, [form]);

  useEffect(() => {
    loadCaptcha(false);
  }, [loadCaptcha]);

  const loginError = (
    serverCode?: string,
    serverMessage?: string,
    retryAfter?: number,
    httpStatus?: number,
  ) => {
    const minutes = Math.max(1, Math.ceil(Number(retryAfter || 60) / 60));
    if (serverCode === 'ACCOUNT_LOCKED' || httpStatus === 423) {
      return intl.formatMessage({ id: 'login.accountLocked' }, { minutes });
    }
    if (serverCode === 'LOGIN_RATE_LIMITED' || httpStatus === 429) {
      return intl.formatMessage({ id: 'login.rateLimited' }, { minutes });
    }
    if (serverCode === 'CAPTCHA_REQUIRED') return t('login.captchaRequired');
    if (serverCode === 'CAPTCHA_INVALID') return t('login.captchaInvalid');
    if (serverCode === 'CAPTCHA_EXPIRED') return t('login.captchaExpired');
    if (serverCode === 'INVALID_CREDENTIALS' || serverMessage === '用户名或密码错误') {
      return t('login.invalidCredentials');
    }
    if (serverCode === 'ACCOUNT_DISABLED' || serverMessage === '用户已被禁用') {
      return t('login.accountDisabled');
    }
    if (serverCode === 'CREDENTIALS_REQUIRED' || serverMessage === '用户名和密码不能为空') {
      return t('login.credentialsRequired');
    }
    if (serverMessage && intl.locale === 'zh-CN') return serverMessage;
    if (serverMessage && !/[\u3400-\u9fff]/.test(serverMessage)) return serverMessage;
    return t('app.loginFailed');
  };

  const onFinish = async (values: {
    username: string;
    password: string;
    captcha_code: string;
  }) => {
    if (!captchaId) {
      message.error(t('login.captchaLoadFailed'));
      await loadCaptcha(true);
      return;
    }

    setLoading(true);
    try {
      const data = await login({
        username: values.username,
        password: values.password,
        captcha_id: captchaId,
        captcha_code: (values.captcha_code || '').trim(),
      });

      if (data.success) {
        localStorage.setItem('token', data.token);
        localStorage.setItem('user', JSON.stringify(data.user));
        await setInitialState((state) => ({ ...state, currentUser: data.user }));
        resetSessionExpiredGuard();
        if (data.user?.must_change_password) {
          message.info(t('login.passwordChangeRequiredNotice'));
        } else {
          message.success(t('app.loginSuccess'));
        }
        history.replace(resolvePostLoginPath());
      } else {
        message.error(loginError(data.code, data.error, data.retry_after));
        await loadCaptcha(true);
      }
    } catch (error: any) {
      const payload = error?.data || error?.response?.data;
      const status = error?.response?.status ?? error?.status;
      message.error(loginError(payload?.code, payload?.error, payload?.retry_after, status));
      await loadCaptcha(true);
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="login-page">
      <div className="login-shell">
        <section className="login-brand-panel" aria-label={t('login.brandAria')}>
          <header className="login-brand">
            <span className="login-brand__mark" aria-hidden="true">
              <VideoCameraOutlined />
            </span>
            <span>
              <strong>{intl.locale === 'en-US' ? SYSTEM_NAME_EN : SYSTEM_NAME_ZH}</strong>
              <small>{t('app.tagline')}</small>
            </span>
          </header>

          <div className="login-brand-copy">
            <span className="login-eyebrow">{t('login.eyebrow')}</span>
            <h1>
              {t('login.heroFirst')}
              <br />
              <span>{t('login.heroSecond')}</span>
            </h1>
            <p>{t('login.description')}</p>
          </div>

          <div className="signal-console" aria-hidden="true">
            <div className="signal-console__header">
              <span className="signal-console__live">
                <i /> {t('login.livePipeline')}
              </span>
              <span>{t('login.node')}</span>
            </div>
            <div className="signal-viewport">
              <span className="signal-viewport__scan" />
              <span className="signal-viewport__target signal-viewport__target--primary" />
              <span className="signal-viewport__target signal-viewport__target--secondary" />
              <span className="signal-viewport__coordinate">{t('login.analysisActive')}</span>
            </div>
            <div className="signal-console__flow">
              <span>{t('login.videoIngestion')}</span>
              <i />
              <span>{t('login.eventAnalysis')}</span>
              <i />
              <span>{t('login.alertResponse')}</span>
            </div>
          </div>

          <div className="login-system-status">
            <CheckCircleFilled aria-hidden="true" />
            <span>{t('login.serviceReady')}</span>
          </div>
        </section>

        <section className="login-access-panel" aria-labelledby="login-title">
          <div className="login-form-wrap">
            <div className="login-mobile-brand">
              <span className="login-brand__mark" aria-hidden="true">
                <VideoCameraOutlined />
              </span>
              <span>
                <strong>{intl.locale === 'en-US' ? SYSTEM_NAME_EN : SYSTEM_NAME_ZH}</strong>
                <small>{t('app.tagline')}</small>
              </span>
            </div>

            <header className="login-header">
              <span className="login-header__label">{t('login.secureAccess')}</span>
              <h2 id="login-title">{t('login.title')}</h2>
              <p>{t('login.instructions')}</p>
            </header>

            <Form
              form={form}
              name="system-login"
              layout="vertical"
              requiredMark={false}
              onFinish={onFinish}
              className="login-form"
            >
              <Form.Item
                name="username"
                label={t('login.username')}
                rules={[{ required: true, message: t('login.usernameRequired') }]}
              >
                <Input
                  autoFocus
                  autoComplete="username"
                  prefix={<UserOutlined className="login-input__icon" />}
                  placeholder={t('login.usernameRequired')}
                  size="large"
                  className="login-input"
                />
              </Form.Item>

              <Form.Item
                name="password"
                label={t('login.password')}
                rules={[{ required: true, message: t('login.passwordRequired') }]}
              >
                <Input.Password
                  autoComplete="current-password"
                  prefix={<LockOutlined className="login-input__icon" />}
                  placeholder={t('login.passwordRequired')}
                  size="large"
                  className="login-input"
                />
              </Form.Item>

              <Form.Item
                label={t('login.captcha')}
                required
                className="login-captcha-item"
              >
                <div className="login-captcha-row">
                  <Form.Item
                    name="captcha_code"
                    noStyle
                    rules={[
                      { required: true, message: t('login.captchaRequired') },
                      {
                        pattern: /^[A-Za-z0-9]{4}$/,
                        message: t('login.captchaFormat'),
                      },
                    ]}
                  >
                    <Input
                      autoComplete="off"
                      maxLength={4}
                      prefix={<SafetyCertificateOutlined className="login-input__icon" />}
                      placeholder={t('login.captchaPlaceholder')}
                      size="large"
                      className="login-input login-captcha-input"
                    />
                  </Form.Item>

                  <button
                    type="button"
                    className="login-captcha-trigger"
                    onClick={() => loadCaptcha(true)}
                    disabled={captchaLoading}
                    aria-label={t('login.refreshCaptcha')}
                    title={t('login.refreshCaptcha')}
                  >
                    {captchaImage ? (
                      <img
                        src={captchaImage}
                        alt={t('login.captchaImageAlt')}
                        className="login-captcha-image"
                      />
                    ) : (
                      <span className="login-captcha-fallback">
                        <ReloadOutlined spin={captchaLoading} />
                        <span>{t('login.captchaReload')}</span>
                      </span>
                    )}
                    <span className="login-captcha-refresh-badge" aria-hidden="true">
                      <ReloadOutlined spin={captchaLoading} />
                    </span>
                  </button>
                </div>
              </Form.Item>

              <Form.Item className="login-submit-item">
                <Button
                  type="primary"
                  htmlType="submit"
                  loading={loading}
                  block
                  size="large"
                  className="login-button"
                >
                  <span>{t('login.submit')}</span>
                  {!loading ? <ArrowRightOutlined aria-hidden="true" /> : null}
                </Button>
              </Form.Item>
            </Form>

            <div className="login-security-note">
              <SafetyCertificateOutlined aria-hidden="true" />
              <span>{t('login.securityNote')}</span>
            </div>

            <footer className="login-footer">
              <LanguageSwitch className="login-language-switch" />
              <span>© 2026 {intl.locale === 'en-US' ? SYSTEM_NAME_EN : SYSTEM_NAME_ZH}</span>
            </footer>
          </div>
        </section>
      </div>
    </main>
  );
}
