import React, { useMemo } from 'react';
import { CheckCircleFilled, CloseCircleFilled, MinusCircleOutlined } from '@ant-design/icons';
import { useIntl } from '@umijs/max';
import { evaluatePasswordStrength } from '@/utils/passwordPolicy';
import './PasswordStrengthIndicator.css';

export interface PasswordStrengthIndicatorProps {
  password?: string;
  username?: string;
  currentPassword?: string;
  showCurrentDiffRule?: boolean;
}

const PasswordStrengthIndicator: React.FC<PasswordStrengthIndicatorProps> = ({
  password = '',
  username,
  currentPassword,
  showCurrentDiffRule = false,
}) => {
  const intl = useIntl();
  const t = (id: string) => intl.formatMessage({ id });

  const evaluation = useMemo(
    () =>
      evaluatePasswordStrength(password, {
        username,
        currentPassword: showCurrentDiffRule ? currentPassword : undefined,
      }),
    [password, username, currentPassword, showCurrentDiffRule],
  );

  const hasInput = password.length > 0;
  const activeSegments = hasInput ? Math.max(1, evaluation.score) : 0;

  const levelLabel =
    evaluation.level === 'empty'
      ? t('password.strength.empty')
      : evaluation.level === 'strong'
        ? t('password.strength.strong')
        : evaluation.level === 'medium'
          ? t('password.strength.medium')
          : t('password.strength.weak');

  const checklist = [
    {
      key: 'length',
      label: t('password.rule.length'),
      passed: evaluation.rules.length,
    },
    {
      key: 'complexity',
      label: t('password.rule.complexity'),
      passed: evaluation.rules.complexity,
    },
    {
      key: 'identity',
      label: t('password.rule.identityAndSpace'),
      passed: evaluation.rules.noWhitespace && evaluation.rules.notUsername,
    },
    {
      key: 'weakPattern',
      label: t('password.rule.noWeakPattern'),
      passed: evaluation.rules.notCommonWeak && evaluation.rules.noWeakPattern,
    },
    ...(showCurrentDiffRule
      ? [
          {
            key: 'different',
            label: t('password.rule.notSameAsCurrent'),
            passed: evaluation.rules.notSameAsCurrent,
          },
        ]
      : []),
  ];

  return (
    <div
      className={`password-strength password-strength--${evaluation.level}`}
      aria-live="polite"
    >
      <div className="password-strength__header">
        <span className="password-strength__label">{t('password.strength.title')}</span>
        <span className={`password-strength__level password-strength__level--${evaluation.level}`}>
          {levelLabel}
        </span>
      </div>

      <div className="password-strength__bars" aria-hidden="true">
        {[1, 2, 3, 4].map((segment) => (
          <span
            key={segment}
            className={[
              'password-strength__bar',
              segment <= activeSegments ? `password-strength__bar--active-${evaluation.level}` : '',
            ]
              .filter(Boolean)
              .join(' ')}
          />
        ))}
      </div>

      <ul className="password-strength__rules">
        {checklist.map((item) => {
          const state = !hasInput ? 'idle' : item.passed ? 'pass' : 'fail';
          return (
            <li
              key={item.key}
              className={`password-strength__rule password-strength__rule--${state}`}
            >
              <span className="password-strength__rule-icon" aria-hidden="true">
                {state === 'pass' ? (
                  <CheckCircleFilled />
                ) : state === 'fail' ? (
                  <CloseCircleFilled />
                ) : (
                  <MinusCircleOutlined />
                )}
              </span>
              <span>{item.label}</span>
            </li>
          );
        })}
      </ul>
    </div>
  );
};

export default PasswordStrengthIndicator;
