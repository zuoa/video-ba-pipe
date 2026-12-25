import { tr } from '@/i18n/tr';
import React, { useState, useEffect } from 'react';
import { Image, Spin } from 'antd';
import AppModal from '../AppModal';
import AppEmptyState from '../AppEmptyState';
import './index.css';

export interface ImagePreviewProps {
  visible: boolean;
  src: string;
  alt?: string;
  title?: string;
  onClose: () => void;
}

const ImagePreview: React.FC<ImagePreviewProps> = ({
  visible,
  src,
  alt = tr("预览图片"),
  title,
  onClose,
}) => {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  useEffect(() => {
    if (visible) {
      setLoading(true);
      setError(false);
    }
  }, [visible, src]);

  return (
    <AppModal
      open={visible}
      onCancel={onClose}
      footer={null}
      kind="media"
      size="xl"
      centered
      width="min(1200px, calc(100vw - 40px))"
      title={title || tr("图片预览")}
      description={alt && alt !== tr("预览图片") ? alt : undefined}
      className="image-preview-modal"
    >
      <div className="preview-container">
        <div className="preview-image-wrapper">
          {error ? (
            <AppEmptyState
              compact
              title={tr("无法加载预览图片")}
              description={tr("图片文件可能已过期或网络暂时不可用")}
            />
          ) : (
            <Image
              src={src}
              alt={alt}
              className={`preview-image ${loading ? 'loading' : ''}`}
              style={{ display: loading ? 'none' : 'block' }}
              preview={false}
              onLoad={() => setLoading(false)}
              onError={() => {
                setLoading(false);
                setError(true);
              }}
            />
          )}
          {loading && !error && (
            <div className="preview-loading">
              <Spin size="large" tip={tr("加载中...")}>
                <div className="preview-loading__placeholder" />
              </Spin>
            </div>
          )}
        </div>
      </div>
    </AppModal>
  );
};

export default ImagePreview;
