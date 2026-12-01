import { tr, trf } from '@/i18n/tr';
import React, { useState, useRef, useEffect } from 'react';
import { Space, message, Spin, Alert, Input, Select, List, Tag, Divider } from 'antd';
import Button from '@/components/common/AppButton';
import {
  ClearOutlined,
  SaveOutlined,
  ReloadOutlined,
  InfoCircleOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
} from '@ant-design/icons';
import { captureFrame } from '../../../services/api';
import './ROIDrawer.css';
import AppModal from '@/components/common/AppModal';

const { TextArea } = Input;
const { Option } = Select;

export interface Point {
  x: number; // 相对坐标 0-1
  y: number; // 相对坐标 0-1
}

export type ROIAnchor =
  | 'top_left'
  | 'top_center'
  | 'top_right'
  | 'center_left'
  | 'center'
  | 'center_right'
  | 'bottom_left'
  | 'bottom_center'
  | 'bottom_right';

const ROI_ANCHOR_OPTIONS: Array<{ value: ROIAnchor; label: string }> = [
  { value: 'top_left', label: tr("左上角") },
  { value: 'top_center', label: tr("上边中点") },
  { value: 'top_right', label: tr("右上角") },
  { value: 'center_left', label: tr("左边中点") },
  { value: 'center', label: tr("中心点") },
  { value: 'center_right', label: tr("右边中点") },
  { value: 'bottom_left', label: tr("左下角") },
  { value: 'bottom_center', label: tr("下边中点") },
  { value: 'bottom_right', label: tr("右下角") },
];

const LEGACY_ANCHOR_VALUE = '__legacy__';

const normalizeROIAnchor = (anchor?: string): ROIAnchor | undefined =>
  ROI_ANCHOR_OPTIONS.some(option => option.value === anchor) ? anchor as ROIAnchor : undefined;

export const getROIAnchorLabel = (anchor?: string): string => {
  const normalized = normalizeROIAnchor(anchor);
  return normalized
    ? ROI_ANCHOR_OPTIONS.find(option => option.value === normalized)!.label
    : tr("原有规则（兼容）");
};

export interface ROIRegion {
  name: string;
  mode: 'pre_mask' | 'post_filter'; // 检测模式
  polygon: Point[]; // 多边形顶点（相对坐标）
  anchor?: ROIAnchor; // 后置过滤时使用的目标框判定点；缺失时沿用算法原有规则
}

export interface ROIDrawerProps {
  visible: boolean;
  videoSourceId: number | null;
  videoSourceName?: string;
  sourceCode?: string;
  initialRegions?: ROIRegion[]; // 多个 ROI 区域
  geometryOnly?: boolean;
  onClose: () => void;
  onSave: (regions: ROIRegion[]) => void; // 保存多个区域
}

const ROIDrawer: React.FC<ROIDrawerProps> = ({
  visible,
  videoSourceId,
  videoSourceName,
  sourceCode,
  initialRegions = [],
  geometryOnly = false,
  onClose,
  onSave,
}) => {
  const [imageData, setImageData] = useState<string>('');
  const [loading, setLoading] = useState(false);
  const [currentPolygon, setCurrentPolygon] = useState<Point[]>([]); // 当前正在绘制的点（像素坐标）
  const [savedRegions, setSavedRegions] = useState<ROIRegion[]>(initialRegions); // 已保存的区域列表
  const [currentRegionName, setCurrentRegionName] = useState<string>(''); // 当前正在编辑的区域名称
  const [currentRegionMode, setCurrentRegionMode] = useState<'pre_mask' | 'post_filter'>('post_filter'); // 当前区域模式
  const [currentRegionAnchor, setCurrentRegionAnchor] = useState<ROIAnchor | undefined>('center');
  const [editingIndex, setEditingIndex] = useState<number>(-1); // -1 表示新建，>=0 表示编辑第几个区域
  const [imageSize, setImageSize] = useState<{ width: number; height: number } | null>(null);

  const canvasRef = useRef<HTMLCanvasElement>(null);
  const imageRef = useRef<HTMLImageElement>(null);

  // 加载视频帧
  const loadFrame = async () => {
    if (!videoSourceId) {
      message.warning(tr("请先选择视频源"));
      return;
    }

    setLoading(true);
    try {
      const response = await captureFrame(videoSourceId);

      // 只有在实时截图失败时才尝试使用 snapshot
      if (response && response.success && response.image) {
        setImageData(response.image);
        message.success(tr("视频帧加载成功"));
        setLoading(false);
        return;
      }

      // 实时截图失败，尝试使用 snapshot
      console.log('实时截图失败，尝试使用快照');
      message.warning(tr("无法获取实时帧，尝试使用快照"));

      try {
        await loadSnapshotFrame();
      } catch (snapshotError) {
        console.error('加载快照也失败:', snapshotError);
        message.error(tr("加载视频帧失败，请检查视频源是否正在运行"));
      }
    } catch (error) {
      console.error('加载视频帧失败:', error);

      // 实时截图抛出异常，尝试使用 snapshot
      message.warning(tr("加载实时帧失败，尝试使用快照"));

      try {
        await loadSnapshotFrame();
      } catch (snapshotError) {
        console.error('加载快照也失败:', snapshotError);
        message.error(tr("加载视频帧失败，请检查视频源是否正在运行"));
      }
    } finally {
      setLoading(false);
    }
  };

  // 加载快照图片
  const loadSnapshotFrame = async () => {
    // 使用 sourceCode 构建快照 URL
    if (!sourceCode) {
      throw new Error(tr("缺少 source_code"));
    }

    const snapshotUrl = `/api/image/snapshots/${sourceCode}.jpg`;

    // 尝试加载图片
    const img = new Image();
    img.crossOrigin = 'anonymous';

    return new Promise<void>((resolve, reject) => {
      img.onload = () => {
        // 将图片转换为 base64
        const canvas = document.createElement('canvas');
        canvas.width = img.width;
        canvas.height = img.height;
        const ctx = canvas.getContext('2d');
        if (ctx) {
          ctx.drawImage(img, 0, 0);
          const base64 = canvas.toDataURL('image/jpeg');
          setImageData(base64);
          message.success(tr("快照加载成功"));
          resolve();
        } else {
          reject(new Error(tr("无法创建 canvas")));
        }
      };
      img.onerror = () => {
        reject(new Error(tr("图片加载失败")));
      };

      img.src = snapshotUrl;
    });
  };

  // 当模态框打开时加载帧
  useEffect(() => {
    if (visible && videoSourceId) {
      loadFrame();
      // 重置状态
      setCurrentPolygon([]);
      setSavedRegions(initialRegions);
      setCurrentRegionName('');
      setCurrentRegionMode('post_filter');
      setCurrentRegionAnchor('center');
      setEditingIndex(-1);
    }
  }, [visible, videoSourceId]);

  // 图像加载完成后绘制
  useEffect(() => {
    if (imageData && imageRef.current) {
      imageRef.current.onload = () => {
        const width = imageRef.current!.width;
        const height = imageRef.current!.height;
        setImageSize({ width, height });
        drawCanvas();
      };
    }
  }, [imageData]);

  // 监听多边形变化，自动重绘
  useEffect(() => {
    if (imageData && canvasRef.current) {
      drawCanvas();
    }
  }, [savedRegions, currentPolygon, imageData]);

  // 绘制画布
  const drawCanvas = () => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx || !imageRef.current) return;

    // 设置画布尺寸匹配图像
    canvas.width = imageRef.current.width;
    canvas.height = imageRef.current.height;

    // 绘制图像
    ctx.drawImage(imageRef.current, 0, 0);

    // 绘制已保存的所有区域
    savedRegions.forEach((region, index) => {
      // 将相对坐标转换为像素坐标
      const pixelPoints = region.polygon.map(point => ({
        x: point.x * canvas.width,
        y: point.y * canvas.height,
      }));
      // 为不同区域使用不同颜色
      const colors = [
        { fill: 'rgba(24, 144, 255, 0.3)', stroke: 'rgba(24, 144, 255, 1)' },    // 蓝色
        { fill: 'rgba(82, 196, 26, 0.3)', stroke: 'rgba(82, 196, 26, 1)' },      // 绿色
        { fill: 'rgba(250, 173, 20, 0.3)', stroke: 'rgba(250, 173, 20, 1)' },    // 橙色
        { fill: 'rgba(191, 106, 255, 0.3)', stroke: 'rgba(191, 106, 255, 1)' },  // 紫色
        { fill: 'rgba(250, 84, 164, 0.3)', stroke: 'rgba(250, 84, 164, 1)' },    // 粉色
      ];
      const color = colors[index % colors.length];
      drawPolygon(ctx, pixelPoints, color.fill, color.stroke, false, region.name);
    });

    // 绘制当前正在绘制的多边形
    if (currentPolygon.length > 0) {
      drawPolygon(ctx, currentPolygon, 'rgba(255, 77, 79, 0.2)', 'rgba(255, 77, 79, 1)', true, currentRegionName || tr("新区域"));
    }
  };

  // 绘制单个多边形
  const drawPolygon = (
    ctx: CanvasRenderingContext2D,
    polygon: Point[],
    fillColor: string,
    strokeColor: string,
    isIncomplete = false,
    label?: string
  ) => {
    if (polygon.length === 0) return;

    ctx.beginPath();
    ctx.moveTo(polygon[0].x, polygon[0].y);

    for (let i = 1; i < polygon.length; i++) {
      ctx.lineTo(polygon[i].x, polygon[i].y);
    }

    if (!isIncomplete) {
      ctx.closePath();
    }

    // 填充半透明底色
    if (!isIncomplete && polygon.length > 2) {
      ctx.fillStyle = fillColor;
      ctx.fill();
    }

    // 绘制边框
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = 3;
    ctx.stroke();

    // 绘制顶点
    polygon.forEach((point, index) => {
      ctx.beginPath();
      ctx.arc(point.x, point.y, 6, 0, Math.PI * 2);
      ctx.fillStyle = index === 0 ? '#52c41a' : '#ffffff';
      ctx.fill();
      ctx.strokeStyle = strokeColor;
      ctx.lineWidth = 2;
      ctx.stroke();
    });

    // 绘制标签（区域名称）
    if (label && polygon.length > 0) {
      // 计算多边形的中心点
      const centerX = polygon.reduce((sum, p) => sum + p.x, 0) / polygon.length;
      const centerY = polygon.reduce((sum, p) => sum + p.y, 0) / polygon.length;

      ctx.font = 'bold 16px Arial';
      const textMetrics = ctx.measureText(label);
      const padding = 6;

      // 绘制标签背景
      ctx.fillStyle = strokeColor;
      ctx.fillRect(
        centerX - textMetrics.width / 2 - padding,
        centerY - 12 - padding,
        textMetrics.width + padding * 2,
        24 + padding * 2
      );

      // 绘制标签文字
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(label, centerX, centerY);
    }
  };

  // 处理画布点击
  const handleCanvasClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const rect = canvas.getBoundingClientRect();
    const scaleX = canvas.width / rect.width;
    const scaleY = canvas.height / rect.height;

    const x = (e.clientX - rect.left) * scaleX;
    const y = (e.clientY - rect.top) * scaleY;

    const newPoint: Point = { x, y };
    const newPolygon = [...currentPolygon, newPoint];

    // 检查是否点击了起点（闭合多边形）
    if (currentPolygon.length >= 3) {
      const startPoint = currentPolygon[0];
      const distance = Math.sqrt(
        Math.pow(x - startPoint.x, 2) + Math.pow(y - startPoint.y, 2)
      );
      if (distance < 15) {
        // 点击起点，闭合多边形
        completePolygon();
        return;
      }
    }

    setCurrentPolygon(newPolygon);
  };

  // 处理画布双击 - 自动完成多边形
  const handleCanvasDoubleClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    // 如果至少有3个点，则闭合多边形
    if (currentPolygon.length >= 3) {
      completePolygon();
    } else if (currentPolygon.length > 0) {
      message.warning(tr("至少需要3个点才能构成多边形"));
    }
  };

  // 完成多边形绘制
  const completePolygon = () => {
    const canvas = canvasRef.current;
    if (!canvas || !imageSize) return;

    if (currentRegionName.trim() === '') {
      message.warning(tr("请先输入区域名称"));
      return;
    }

    // 将像素坐标转换为相对坐标 (0-1)
    const normalizedPolygon = currentPolygon.map(point => ({
      x: point.x / canvas.width,
      y: point.y / canvas.height,
    }));
    if (geometryOnly) {
      const area = normalizedPolygon.reduce((sum, point, index) => {
        const next = normalizedPolygon[(index + 1) % normalizedPolygon.length];
        return sum + point.x * next.y - next.x * point.y;
      }, 0);
      if (Math.abs(area) < Number.EPSILON) {
        message.warning(tr("区域面积必须大于零"));
        return;
      }
    }

    const existingRegion = editingIndex >= 0 ? savedRegions[editingIndex] : undefined;
    const newRegion: ROIRegion = {
      ...(existingRegion || {}),
      name: currentRegionName,
      mode: geometryOnly ? 'post_filter' : currentRegionMode,
      polygon: normalizedPolygon,
    };
    if (!geometryOnly && currentRegionMode === 'post_filter' && currentRegionAnchor) {
      newRegion.anchor = currentRegionAnchor;
    } else {
      delete newRegion.anchor;
    }

    if (editingIndex >= 0) {
      // 编辑模式：更新现有区域
      const updatedRegions = [...savedRegions];
      updatedRegions[editingIndex] = newRegion;
      setSavedRegions(updatedRegions);
      message.success(trf("ROI 区域 \"__VAR0__\" 已更新", [currentRegionName]));
    } else {
      // 新建模式：添加新区域
      setSavedRegions([...savedRegions, newRegion]);
      message.success(trf("ROI 区域 \"__VAR0__\" 已添加", [currentRegionName]));
    }

    // 重置当前绘制状态
    setCurrentPolygon([]);
    setCurrentRegionName('');
    setCurrentRegionAnchor('center');
    setEditingIndex(-1);
  };

  // 清除当前绘制
  const handleClearCurrent = () => {
    setCurrentPolygon([]);
    setCurrentRegionName('');
    setCurrentRegionAnchor('center');
    setEditingIndex(-1);
  };

  // 删除指定区域
  const handleDeleteRegion = (index: number) => {
    const updatedRegions = savedRegions.filter((_, i) => i !== index);
    setSavedRegions(updatedRegions);
    message.success(trf("ROI 区域 \"__VAR0__\" 已删除", [savedRegions[index].name]));
  };

  // 编辑指定区域
  const handleEditRegion = (index: number) => {
    const region = savedRegions[index];
    const canvas = canvasRef.current;
    if (!canvas || !imageSize) return;

    // 将相对坐标转换为像素坐标
    const pixelPolygon = region.polygon.map(point => ({
      x: point.x * canvas.width,
      y: point.y * canvas.height,
    }));

    setCurrentPolygon(pixelPolygon);
    setCurrentRegionName(region.name);
    setCurrentRegionMode(region.mode);
    setCurrentRegionAnchor(normalizeROIAnchor(region.anchor));
    setEditingIndex(index);
    message.info(trf("正在编辑区域 \"__VAR0__\"", [region.name]));
  };

  // 清除所有已保存的区域
  const handleClearAllRegions = () => {
    setSavedRegions([]);
    setCurrentPolygon([]);
    setCurrentRegionName('');
    setCurrentRegionAnchor('center');
    setEditingIndex(-1);
    message.success(tr("所有 ROI 区域已清除"));
  };

  // 撤销最后一个点
  const handleUndoLastPoint = () => {
    if (currentPolygon.length > 0) {
      setCurrentPolygon(currentPolygon.slice(0, -1));
    }
  };

  // 保存所有 ROI 区域
  const handleSave = () => {
    if (!geometryOnly && savedRegions.length === 0) {
      message.warning(tr("请先绘制至少一个 ROI 区域"));
      return;
    }

    // 保存的是所有区域
    onSave(savedRegions);
    message.success(trf("已保存 __VAR0__ 个 ROI 区域", [savedRegions.length]));
    onClose();
  };

  return (
    <AppModal
      title={tr("ROI 区域绘制")}
      description={videoSourceName || tr("在视频画面上定义需要分析的区域")}
      kind="fullscreen"
      size="full"
      bodyMode="canvas"
      className="roi-drawer-modal"
      open={visible}
      onCancel={onClose}
      footer={null}
    >
      <div className="roi-drawer-container">
        <div className="roi-controls">
          <Space direction="vertical" style={{ width: '100%' }}>
            <Button
              type="primary"
              icon={<ReloadOutlined />}
              onClick={loadFrame}
              loading={loading}
              block
            >
              {tr("重新加载帧")}
            </Button>

            <div className="control-divider" />

            <Alert
              message={tr("操作说明")}
              description={
                <ul style={{ margin: 0, paddingLeft: 20 }}>
                  <li>{geometryOnly ? tr("输入区域名称") : tr("输入区域名称，选择检测模式")}</li>
                  <li>{tr("点击画布添加多边形顶点")}</li>
                  <li>{tr("至少需要 3 个点")}</li>
                  <li><strong>{tr("双击")}</strong>{tr("或")}<strong>{tr("点击起点")}</strong>{tr("完成当前区域")}</li>
                  {!geometryOnly ? <li>{tr("可以绘制多个区域，每个区域独立配置")}</li> : null}
                </ul>
              }
              type="info"
              icon={<InfoCircleOutlined />}
              showIcon
            />

            <div className="control-divider" />

            {/* 当前区域配置 */}
            <div style={{ background: '#f5f5f5', padding: 12, borderRadius: 4 }}>
              <div style={{ marginBottom: 8, fontWeight: 'bold' }}>
                {editingIndex >= 0 ? tr("编辑区域") : tr("新区域配置")}
              </div>
              <Input
                placeholder={tr("区域名称（如：大门、停车场）")}
                value={currentRegionName}
                onChange={(e) => setCurrentRegionName(e.target.value)}
                style={{ marginBottom: 8 }}
                disabled={editingIndex >= 0}
              />
              {!geometryOnly ? (
                <>
                  <Select
                    value={currentRegionMode}
                    onChange={setCurrentRegionMode}
                    style={{ width: '100%' }}
                    disabled={editingIndex >= 0}
                  >
                    <Option value="pre_mask">{tr("前置掩码 (检测前屏蔽)")}</Option>
                    <Option value="post_filter">{tr("后置过滤 (检测后过滤)")}</Option>
                  </Select>
                  <label
                    htmlFor="roi-anchor-select"
                    style={{ display: 'block', marginTop: 10, marginBottom: 4, color: '#595959' }}
                  >
                    {tr("目标框判定点")}
                  </label>
                  <Select
                    id="roi-anchor-select"
                    aria-label={tr("目标框判定点")}
                    value={currentRegionAnchor || LEGACY_ANCHOR_VALUE}
                    onChange={(value: ROIAnchor | typeof LEGACY_ANCHOR_VALUE) => {
                      setCurrentRegionAnchor(value === LEGACY_ANCHOR_VALUE ? undefined : value);
                    }}
                    style={{ width: '100%' }}
                    disabled={currentRegionMode !== 'post_filter'}
                  >
                    {!currentRegionAnchor && (
                      <Option value={LEGACY_ANCHOR_VALUE} disabled>
                        {tr("原有规则（兼容）")}
                      </Option>
                    )}
                    {ROI_ANCHOR_OPTIONS.map(option => (
                      <Option key={option.value} value={option.value}>{option.label}</Option>
                    ))}
                  </Select>
                </>
              ) : null}
            </div>

            <div className="control-divider" />

            <Button
              icon={<ClearOutlined />}
              onClick={handleUndoLastPoint}
              disabled={currentPolygon.length === 0}
              block
            >
              {tr("撤销上一个点")}
            </Button>

            <Button
              icon={<ClearOutlined />}
              onClick={handleClearCurrent}
              disabled={currentPolygon.length === 0}
              block
            >
              {tr("清除当前绘制")}
            </Button>

            <Button
              danger
              icon={<ClearOutlined />}
              onClick={handleClearAllRegions}
              disabled={savedRegions.length === 0}
              block
            >
              {tr("清除所有区域")}
            </Button>

            <div className="control-divider" />

            {/* 已保存的区域列表 */}
            {savedRegions.length > 0 && (
              <>
                <div style={{ marginBottom: 8, fontWeight: 'bold' }}>
                  {tr("已保存区域 (")}{savedRegions.length})
                </div>
                <div style={{ maxHeight: 200, overflow: 'auto' }}>
                  {savedRegions.map((region, index) => (
                    <div
                      key={index}
                      style={{
                        background: editingIndex === index ? '#e6f7ff' : '#fafafa',
                        border: editingIndex === index ? '1px solid #1890ff' : '1px solid #d9d9d9',
                        borderRadius: 4,
                        padding: 8,
                        marginBottom: 8,
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <div style={{ flex: 1 }}>
                          <div style={{ fontWeight: 'bold', fontSize: 13 }}>
                            {region.name}
                          </div>
                          {!geometryOnly ? (
                            <>
                              <Tag color={region.mode === 'pre_mask' ? 'blue' : 'green'}>
                                {region.mode === 'pre_mask' ? tr("前置掩码") : tr("后置过滤")}
                              </Tag>
                              {region.mode === 'post_filter' ? <Tag>{getROIAnchorLabel(region.anchor)}</Tag> : null}
                            </>
                          ) : null}
                          <div style={{ fontSize: 11, color: '#8c8c8c', marginTop: 4 }}>
                            {region.polygon.length} {tr("个顶点")}
                          </div>
                        </div>
                        <Space size="small">
                          <Button
                            size="small"
                            icon={<EditOutlined />}
                            onClick={() => handleEditRegion(index)}
                            disabled={currentPolygon.length > 0}
                          >
                            {tr("编辑")}
                          </Button>
                          <Button
                            size="small"
                            danger
                            icon={<DeleteOutlined />}
                            onClick={() => handleDeleteRegion(index)}
                          >
                            {tr("删除")}
                          </Button>
                        </Space>
                      </div>
                    </div>
                  ))}
                </div>

                <div className="control-divider" />
              </>
            )}

            <div className="stats">
              <div>{tr("已保存区域:")} {savedRegions.length} {tr("个")}</div>
              <div>{tr("当前顶点:")} {currentPolygon.length} {tr("个")}</div>
            </div>

            <div className="control-divider" />

            <Button
              type="primary"
              icon={<SaveOutlined />}
              onClick={handleSave}
              disabled={!geometryOnly && savedRegions.length === 0}
              size="large"
              block
            >
              {tr("保存所有区域")}
            </Button>
          </Space>
        </div>

        <div className="roi-canvas-wrapper">
          {loading ? (
            <div className="canvas-loading">
              <Spin tip={tr("加载视频帧中...")} />
            </div>
          ) : imageData ? (
            <canvas
              ref={canvasRef}
              className="roi-canvas"
              onClick={handleCanvasClick}
              onDoubleClick={handleCanvasDoubleClick}
            />
          ) : (
            <div className="canvas-empty">
              <InfoCircleOutlined style={{ fontSize: 48, color: '#d9d9d9' }} />
              <p>{tr("点击\"重新加载帧\"按钮加载视频帧")}</p>
            </div>
          )}

          {/* 隐藏的 img 元素用于加载图像 */}
          <img ref={imageRef} src={imageData} style={{ display: 'none' }} alt="" />
        </div>
      </div>
    </AppModal>
  );
};

export default ROIDrawer;
