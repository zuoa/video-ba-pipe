import { defineConfig } from '@umijs/max';

const apiProxyTarget = process.env.API_PROXY_TARGET || 'http://10.0.4.147:5002';

export default defineConfig({
  title: 'app.title',
  locale: {
    default: 'zh-CN',
    baseNavigator: true,
    useLocalStorage: true,
    antd: true,
    title: true,
  },
  define: {
    'process.env.UMI_APP_VERSION': JSON.stringify(process.env.UMI_APP_VERSION || ''),
  },
  antd: {
    configProvider: {
      theme: {
        token: {
          colorPrimary: '#14202b',
        },
      },
    },
  },
  access: {},
  model: {},
  initialState: {},
  request: {},
  layout: false,
  routes: [
    {
      path: '/login',
      component: './login',
      layout: false,
    },
    {
      path: '/',
      redirect: '/dashboard',
    },
    {
      name: '仪表板',
      path: '/dashboard',
      component: './dashboard',
      icon: 'DashboardOutlined',
    },
    {
      name: '客流统计',
      path: '/people-flow',
      component: './people-flow',
      icon: 'TeamOutlined',
    },
    {
      name: '工作流',
      path: '/workflows',
      component: './workflows',
      icon: 'ApartmentOutlined',
    },
    {
      name: '编排测试结果',
      path: '/workflow-test-results',
      component: './workflow-test-results',
      icon: 'ExperimentOutlined',
    },
    {
      name: '工作流编辑器',
      path: '/workflows/editor/:id',
      component: './workflows/editor',
      layout: false,
    },
    {
      name: '算法',
      path: '/algorithms',
      component: './algorithms',
      icon: 'ExperimentOutlined',
    },
    {
      name: '算法配置向导',
      path: '/algorithms/wizard',
      component: './algorithms/wizard',
    },
    {
      name: '视频源',
      path: '/video-sources',
      component: './video-sources',
      icon: 'VideoCameraOutlined',
    },
    {
      name: '告警导出',
      path: '/alerts/exports',
      component: './alerts/exports',
    },
    {
      name: '告警',
      path: '/alerts',
      component: './alerts',
      icon: 'AlertOutlined',
    },
    {
      name: '告警大屏',
      path: '/alert-wall',
      component: './alert-wall',
      icon: 'DesktopOutlined',
      layout: false,
    },
    {
      name: '模型',
      path: '/models',
      component: './model-management',
      icon: 'FunctionOutlined',
    },
    {
      name: '人脸识别',
      path: '/face-galleries',
      component: './face-galleries',
      icon: 'ScanOutlined',
    },
    {
      name: '行人 ReID',
      path: '/reid-models',
      component: './reid-models',
      icon: 'IdcardOutlined',
    },
    {
      name: '脚本',
      path: '/scripts',
      component: './scripts',
      icon: 'CodeOutlined',
    },
    {
      name: '外部 API',
      path: '/external-apis',
      component: './external-apis',
      icon: 'ApiOutlined',
    },
    {
      name: 'API 文档',
      path: '/api-docs',
      component: './api-docs',
      icon: 'ReadOutlined',
    },
    {
      path: '/admin/gpu-calculator',
      redirect: '/gpu-calculator',
    },
    {
      name: '算力计算器',
      path: '/gpu-calculator',
      component: './gpu-calculator',
      icon: 'CalculatorOutlined',
    },
    {
      name: '用户管理',
      path: '/users',
      component: './users',
      icon: 'UserOutlined',
    },
    {
      name: '审计日志',
      path: '/audit-logs',
      component: './audit-logs',
      icon: 'AuditOutlined',
    },
    {
      name: '系统设置',
      path: '/system-settings',
      component: './system-settings',
      icon: 'SettingOutlined',
    },
  ],
  npmClient: 'npm',
  proxy: {
    '/api': {
      target: apiProxyTarget,
      changeOrigin: true,
      // Avoid HPM HPE_UNEXPECTED_CONTENT_LENGTH for range video responses
      onProxyReq: (proxyReq) => {
        proxyReq.removeHeader('accept-encoding');
      },
      onProxyRes: (proxyRes) => {
        const hasTE = !!proxyRes.headers['transfer-encoding'];
        if (hasTE && proxyRes.headers['content-length']) {
          delete proxyRes.headers['content-length'];
        }
      },
    },
    '/media': {
      target: apiProxyTarget,
      changeOrigin: true,
    },
  },
  esbuildMinifyIIFE: true,
});
