import { tr } from '@/i18n/tr';
import React, { useState } from 'react';
import { Alert, Form, Input, Select, Row, Col, message, Upload, Radio, Switch } from 'antd';
import { InboxOutlined } from '@ant-design/icons';
import { useNavigate } from '@umijs/max';
import { uploadModel, importModelFromSource } from '@/services/api';
import type { RcFile, UploadFile } from 'antd/es/upload/interface';
import { AppButton, AppModal } from '@/components/common';

const { TextArea } = Input;
const { Dragger } = Upload;

interface UploadModalProps {
  visible: boolean;
  onCancel: () => void;
  onSuccess: () => void;
}

const modelTypes = ['YOLO', 'OCR', 'RKNN', 'ONNX', 'TensorRT', 'PyTorch', 'TFLite', 'Custom'];
const frameworks = ['ultralytics', 'paddleocr', 'rknn', 'onnx', 'tensorrt', 'pytorch', 'tflite', 'custom'];

const extensionModelHints: Record<string, { model_type: string; framework: string }> = {
  '.pt': { model_type: 'YOLO', framework: 'ultralytics' },
  '.pth': { model_type: 'PyTorch', framework: 'pytorch' },
  '.safetensors': { model_type: 'PyTorch', framework: 'pytorch' },
  '.onnx': { model_type: 'ONNX', framework: 'onnx' },
  '.engine': { model_type: 'TensorRT', framework: 'tensorrt' },
  '.tflite': { model_type: 'TFLite', framework: 'tflite' },
  '.rknn': { model_type: 'RKNN', framework: 'rknn' },
};

const UploadModal: React.FC<UploadModalProps> = ({ visible, onCancel, onSuccess }) => {
  const navigate = useNavigate();
  const [form] = Form.useForm();
  const [fileList, setFileList] = useState<UploadFile[]>([]);
  const [uploading, setUploading] = useState(false);
  const sourceType = Form.useWatch('source_type', form) || 'local';
  const modelType = Form.useWatch('model_type', form) || 'YOLO';
  const modelRole = Form.useWatch('model_role', form);
  const isOcrModel = modelType === 'OCR';

  const handleOk = async () => {
    try {
      const values = await form.validateFields();

      setUploading(true);

      if (values.source_type === 'local') {
        if (fileList.length === 0) {
          message.error(tr("请选择模型文件"));
          return;
        }

        // 获取真实的 File 对象
        const file = fileList[0].originFileObj || fileList[0];
        if (!file || !(file instanceof File)) {
          message.error(tr("文件对象无效，请重新选择文件"));
          return;
        }

        await uploadModel(file as File, {
          name: values.name,
          model_type: values.model_type,
          model_role: values.model_role,
          framework: values.framework,
          version: values.version,
          input_shape: values.input_shape,
          model_postprocess: values.model_postprocess,
          description: values.description,
        });

        message.success(tr("模型上传成功"));
      } else if (values.source_type === 'url') {
        await importModelFromSource({
          source_type: 'url',
          name: values.name,
          model_type: values.model_type,
          model_role: values.model_role,
          framework: values.framework,
          version: values.version,
          input_shape: values.input_shape,
          model_postprocess: values.model_postprocess,
          description: values.description,
          source_url: values.source_url,
        });
        message.success(tr("模型拉取成功"));
      } else {
        await importModelFromSource({
          source_type: 'huggingface',
          name: values.name,
          model_type: values.model_type,
          model_role: values.model_role,
          framework: values.framework,
          version: values.version,
          input_shape: values.input_shape,
          model_postprocess: values.model_postprocess,
          description: values.description,
          repo_id: values.repo_id,
          filename: values.repo_filename,
          revision: values.revision,
          hf_token: values.hf_token,
          use_hf_mirror: values.use_hf_mirror,
        });
        message.success(tr("Hugging Face 模型拉取成功"));
      }

      form.resetFields();
      setFileList([]);
      onSuccess();
    } catch (error: any) {
      message.error(error?.message || error?.response?.data?.error || tr("上传失败"));
    } finally {
      setUploading(false);
    }
  };

  const handleCancel = () => {
    form.resetFields();
    setFileList([]);
    onCancel();
  };

  const uploadProps = {
    name: 'file',
    multiple: false,
    fileList,
    beforeUpload: (file: RcFile) => {
      const validExtensions = isOcrModel
        ? ['.zip', '.tar', '.tar.gz', '.tgz', '.rknn']
        : ['.pt', '.pth', '.safetensors', '.onnx', '.engine', '.bin', '.tflite', '.xml', '.param', '.json', '.rknn'];
      const lowerFileName = file.name.toLowerCase();
      const isValid = validExtensions.some(ext => lowerFileName.endsWith(ext));

      if (!isValid) {
        message.error(isOcrModel
          ? tr("OCR 模型支持 .rknn，或 .zip、.tar、.tar.gz、.tgz 压缩包")
          : tr("只支持 .pt、.safetensors、.onnx、.engine、.rknn 等模型文件格式"));
        return Upload.LIST_IGNORE;
      }

      setFileList([{
        uid: file.uid,
        name: file.name,
        status: 'done',
        originFileObj: file,
      }]);
      if (isOcrModel) {
        const rknnFile = lowerFileName.endsWith('.rknn');
        form.setFieldsValue({
          framework: rknnFile ? 'rknn' : 'paddleocr',
          input_shape: rknnFile
            ? (form.getFieldValue('input_shape') || (modelRole === 'recognition' ? '48x320' : '480x480'))
            : form.getFieldValue('input_shape'),
        });
      } else {
        const matchedExt = Object.keys(extensionModelHints).find(ext => lowerFileName.endsWith(ext));
        if (matchedExt) {
          form.setFieldsValue(extensionModelHints[matchedExt]);
        }
      }
      return false;
    },
    onRemove: () => {
      setFileList([]);
    },
  };

  return (
    <AppModal
      kind="form"
      title={tr("导入模型")}
      description={tr("从本地、URL 或 Hugging Face 添加可供算法使用的模型")}
      open={visible}
      onCancel={handleCancel}
      onOk={handleOk}
      confirmLoading={uploading}
      cancelButtonProps={{ disabled: uploading }}
      okButtonProps={{ disabled: uploading }}
      closable={!uploading}
      keyboard={!uploading}
      size="md"
      okText={sourceType === 'local' ? tr("上传模型") : tr("拉取模型")}
      cancelText={tr("取消")}
    >
      <Alert
        type="info"
        showIcon
        message={tr("行人 ReID 特征模型请在“行人 ReID”页面单独上传并校验，以便按平台自动选择 ONNX / TensorRT / RKNN 制品。")}
        action={
          <AppButton
            size="small"
            variant="text"
            tone="info"
            onClick={() => {
              handleCancel();
              navigate('/reid-models');
            }}
          >
            {tr("前往行人 ReID")}
          </AppButton>
        }
      />
      <Form
        form={form}
        layout="vertical"
        style={{ marginTop: 16 }}
        initialValues={{
          source_type: 'local',
          version: 'v1.0',
          revision: 'main',
          use_hf_mirror: false,
          model_type: 'YOLO',
          framework: 'ultralytics',
        }}
        onValuesChange={(changedValues) => {
          if (changedValues.source_type && changedValues.source_type !== 'local') {
            setFileList([]);
          }
          if (changedValues.model_type === 'OCR') {
            form.setFieldsValue({ framework: 'paddleocr', input_shape: undefined });
            setFileList([]);
          } else if (changedValues.model_type) {
            form.setFieldValue('model_role', undefined);
          }
          if (changedValues.model_role && fileList[0]?.name.toLowerCase().endsWith('.rknn')) {
            const currentShape = form.getFieldValue('input_shape');
            if (!currentShape || currentShape === '480x480' || currentShape === '48x320') {
              form.setFieldValue(
                'input_shape',
                changedValues.model_role === 'recognition' ? '48x320' : '480x480',
              );
            }
          }
        }}
      >
        <Form.Item label={tr("导入方式")} name="source_type">
          <Radio.Group optionType="button" buttonStyle="solid">
            <Radio.Button value="local">{tr("本地上传")}</Radio.Button>
            <Radio.Button value="url">{tr("URL 拉取")}</Radio.Button>
            <Radio.Button value="huggingface">Hugging Face</Radio.Button>
          </Radio.Group>
        </Form.Item>

        <Row gutter={16}>
          <Col span={12}>
            <Form.Item
              label={tr("模型名称")}
              name="name"
              rules={[{ required: sourceType === 'local', message: tr("请输入模型名称") }]}
            >
              <Input placeholder={tr("例如: YOLOv8n Person（URL/HF可留空自动取文件名）")} />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item label={tr("版本")} name="version">
              <Input />
            </Form.Item>
          </Col>
        </Row>

        <Row gutter={16}>
          <Col span={12}>
            <Form.Item
              label={tr("模型类型")}
              name="model_type"
              rules={[{ required: true, message: tr("请选择模型类型") }]}
            >
              <Select placeholder={tr("选择类型")}>
                {modelTypes.map((type) => (
                  <Select.Option key={type} value={type}>
                    {type}
                  </Select.Option>
                ))}
              </Select>
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item
              label={tr("框架")}
              name="framework"
              rules={[{ required: true, message: tr("请选择框架") }]}
            >
              <Select placeholder={tr("选择框架")} disabled={isOcrModel}>
                {frameworks.map((fw) => (
                  <Select.Option key={fw} value={fw}>
                    {fw}
                  </Select.Option>
                ))}
              </Select>
            </Form.Item>
          </Col>
        </Row>

        {isOcrModel ? (
          <Form.Item
            label={tr("OCR 模型角色")}
            name="model_role"
            rules={[{ required: true, message: tr("请选择 OCR 模型角色") }]}
            extra={tr("检测模型定位文字区域，识别模型转换成文字。RK 平台上传 .rknn，CPU/CUDA 上传 PaddleOCR 推理压缩包。")}
          >
            <Radio.Group>
              <Radio.Button value="detection">{tr("文字检测")}</Radio.Button>
              <Radio.Button value="recognition">{tr("文字识别")}</Radio.Button>
            </Radio.Group>
          </Form.Item>
        ) : null}

        <Form.Item
          label={tr("输入尺寸")}
          name="input_shape"
          extra={isOcrModel ? tr("RKNN 推荐：检测 480x480，识别 48x320。留空时服务端会写入该默认值。") : undefined}
        >
          <Input placeholder={isOcrModel ? (modelRole === 'recognition' ? '48x320' : '480x480') : tr("例如: 640x640")} />
        </Form.Item>

        <Form.Item
          label={tr("模型后处理")}
          name="model_postprocess"
          extra={tr("可选。用于 RKNN/ONNX 模型的模型级输出适配，填写 JSON 对象。")}
          rules={[
            {
              validator: (_, value) => {
                if (!value) {
                  return Promise.resolve();
                }
                try {
                  const parsed = JSON.parse(value);
                  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
                    return Promise.reject(new Error(tr("必须填写 JSON 对象")));
                  }
                  return Promise.resolve();
                } catch (error) {
                  return Promise.reject(new Error(tr("JSON 格式错误")));
                }
              },
            },
          ]}
        >
          <TextArea
            rows={4}
            placeholder={tr("例如: {\"layout\":\"channels_first\",\"strides\":[8,16,32],\"reg_max\":16}")}
          />
        </Form.Item>

        <Form.Item label={tr("描述")} name="description">
          <TextArea rows={3} placeholder={tr("模型功能描述、适用场景等...")} />
        </Form.Item>

        {sourceType === 'local' && (
          <Form.Item label={tr("模型文件")} required>
            <Dragger {...uploadProps} style={{ padding: '20px 0' }}>
              <p className="ant-upload-drag-icon">
                <InboxOutlined style={{ fontSize: 48, color: 'var(--app-text-muted)' }} />
              </p>
              <p className="ant-upload-text">{tr("点击或拖拽文件到此区域上传")}</p>
              <p className="ant-upload-hint">
                {isOcrModel
                  ? tr("支持 .rknn，或包含单个 PaddleOCR/RKNN 模型的 ZIP/TAR 压缩包")
                  : tr("支持 .pt, .safetensors, .onnx, .engine, .rknn 等格式")}
              </p>
            </Dragger>
          </Form.Item>
        )}

        {sourceType === 'url' && (
          <Form.Item
            label={tr("模型直链 URL")}
            name="source_url"
            rules={[{ required: true, message: tr("请输入可下载的模型 URL") }]}
          >
            <Input placeholder="https://example.com/models/model.rknn" />
          </Form.Item>
        )}

        {sourceType === 'huggingface' && (
          <>
            <Form.Item
              label={tr("仓库 ID")}
              name="repo_id"
              rules={[{ required: true, message: tr("请输入仓库ID，例如 user/repo") }]}
            >
              <Input placeholder={tr("例如: PaddlePaddle/PP-YOLOE")} />
            </Form.Item>
            <Form.Item
              label={tr("模型文件路径")}
              name="repo_filename"
              rules={[{ required: true, message: tr("请输入仓库内模型文件路径") }]}
            >
              <Input placeholder={tr("例如: model.onnx 或 weights/model.rknn")} />
            </Form.Item>
            <Row gutter={16}>
              <Col span={12}>
                <Form.Item label="Revision" name="revision">
                  <Input placeholder="main" />
                </Form.Item>
              </Col>
              <Col span={12}>
                <Form.Item label={tr("HF Token（私有仓库可选）")} name="hf_token">
                  <Input.Password placeholder="hf_xxx" />
                </Form.Item>
              </Col>
            </Row>
            <Form.Item
              label={tr("国内镜像")}
              name="use_hf_mirror"
              valuePropName="checked"
              extra={tr("开启后使用服务端配置的国内镜像（默认 hf-mirror.com）；关闭时使用 Hugging Face 官方源。")}
            >
              <Switch checkedChildren={tr("使用镜像")} unCheckedChildren={tr("官方源")} />
            </Form.Item>
          </>
        )}

        <Form.Item name="enabled" valuePropName="checked" initialValue={true} hidden>
          <Input />
        </Form.Item>
      </Form>
    </AppModal>
  );
};

export default UploadModal;
