import { tr } from '@/i18n/tr';
import React from 'react';
import { Alert } from 'antd';
import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  MinusCircleOutlined,
} from '@ant-design/icons';
import './ValidationModal.css';
import AppModal from '@/components/common/AppModal';

export interface ValidationModalProps {
  visible: boolean;
  validation?: any;
  onClose: () => void;
}

const ValidationModal: React.FC<ValidationModalProps> = ({
  visible,
  validation,
  onClose,
}) => {
  if (!validation) return null;

  const items = [
    { label: tr("语法检查"), passed: validation.syntax_valid, error: validation.syntax_error, optional: false },
    { label: tr("process函数"), passed: validation.has_process, optional: false },
    { label: tr("init函数"), passed: validation.has_init, optional: true },
    { label: tr("cleanup函数"), passed: validation.has_cleanup, optional: true },
    { label: 'SCRIPT_METADATA', passed: validation.has_metadata, optional: false },
    { label: tr("整体评估"), passed: validation.is_valid, optional: false },
  ];

  return (
    <AppModal
      title={tr("语法验证结果")}
      description={tr("检查脚本结构和运行入口是否完整")}
      kind="inspect"
      size="sm"
      open={visible}
      onCancel={onClose}
      onOk={onClose}
      okText={tr("关闭")}
      cancelButtonProps={{ style: { display: 'none' } }}
      className="validation-modal"
      centered
    >
      <div className="validation-content">
        {items.map((item, index) => (
          <div key={index} className="validation-item">
            <div className="validation-item-header">
              <span className="validation-label">{item.label}</span>
              <span className={`validation-status ${item.passed ? 'passed' : item.optional ? 'optional' : 'failed'}`}>
                {item.passed ? (
                  <CheckCircleOutlined />
                ) : item.optional ? (
                  <MinusCircleOutlined />
                ) : (
                  <CloseCircleOutlined />
                )}
              </span>
            </div>
            {item.error && !item.passed && (
              <Alert
                className="validation-item-alert"
                type="error"
                showIcon
                message={
                  <>
                    {tr("第")} {item.error.line} {tr("行:")} {item.error.message}
                  </>
                }
              />
            )}
          </div>
        ))}
      </div>
    </AppModal>
  );
};

export default ValidationModal;
