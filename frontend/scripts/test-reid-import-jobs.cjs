const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const modulePath = path.resolve(__dirname, '../src/pages/reid-models/importJobs.ts');
const transpiled = ts.transpileModule(
  fs.readFileSync(modulePath, 'utf8'),
  {
    compilerOptions: {
      target: ts.ScriptTarget.ES2020,
      module: ts.ModuleKind.CommonJS,
    },
  },
).outputText;

const exportsObj = {};
vm.runInNewContext(transpiled, {
  exports: exportsObj,
  module: { exports: exportsObj },
});

const { getVisibleImportJobs, isActiveImport } = exportsObj;
assert.equal(typeof getVisibleImportJobs, 'function', 'getVisibleImportJobs should be exported');
assert.equal(typeof isActiveImport, 'function', 'isActiveImport should be exported');

function makeJob(overrides) {
  return {
    id: 1,
    bundle_id: 10,
    artifact_id: null,
    is_default_install: false,
    is_catalog_install: true,
    status: 'completed',
    progress: 100,
    error: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

function visibleIds(bundle) {
  return Array.from(getVisibleImportJobs(bundle), (job) => job.id);
}

// 1. 空列表与 null/undefined 兜底
assert.deepEqual(visibleIds(null), []);
assert.deepEqual(visibleIds(undefined), []);
assert.deepEqual(visibleIds({ import_jobs: [] }), []);

// 2. 历史失败 + 最新 completed 仅返回最新 completed，且不修改原数组
const historicalAndCompleted = [
  makeJob({
    id: 1,
    status: 'failed',
    error: '旧下载网络超时',
    created_at: '2026-01-01T08:00:00Z',
    updated_at: '2026-01-01T08:01:00Z',
  }),
  makeJob({
    id: 2,
    status: 'completed',
    artifact_id: 101,
    created_at: '2026-01-01T08:05:00Z',
    updated_at: '2026-01-01T08:06:00Z',
  }),
  makeJob({
    id: 3,
    status: 'completed',
    artifact_id: 102,
    created_at: '2026-01-01T09:00:00Z',
    updated_at: '2026-01-01T09:02:00Z',
  }),
];
const originalIds = historicalAndCompleted.map((job) => job.id);
const visibleCompleted = Array.from(getVisibleImportJobs({
  import_jobs: historicalAndCompleted,
  validation_status: 'passed',
  validated_at: '2026-01-01T09:02:10Z',
}));
assert.deepEqual(visibleCompleted.map((job) => job.id), [3]);
assert.equal(visibleCompleted[0].status, 'completed');
assert.deepEqual(
  historicalAndCompleted.map((job) => job.id),
  originalIds,
  'getVisibleImportJobs should not mutate input array',
);

// 3. 多条历史失败仅返回最新一条失败（分别校验时间戳降序、同时间与无时间按 ID 降序）
assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({
        id: 11,
        status: 'failed',
        error: '第一次失败',
        updated_at: '2026-01-02T10:00:00Z',
      }),
      makeJob({
        id: 15,
        status: 'failed',
        error: '最新失败',
        updated_at: '2026-01-02T10:05:00Z',
      }),
      makeJob({
        id: 12,
        status: 'failed',
        error: '中间失败',
        updated_at: '2026-01-02T10:02:00Z',
      }),
    ],
    validation_status: 'failed',
    validated_at: '2026-01-02T10:05:00Z',
  }),
  [15],
);

assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({ id: 21, status: 'failed', error: 'err-21', updated_at: '2026-01-02T10:00:00Z' }),
      makeJob({ id: 23, status: 'failed', error: 'err-23', updated_at: '2026-01-02T10:00:00Z' }),
    ],
    validation_status: 'unvalidated',
  }),
  [23],
);

assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({ id: 31, status: 'failed', error: 'err-31', created_at: null, updated_at: null }),
      makeJob({ id: 34, status: 'failed', error: 'err-34', created_at: undefined, updated_at: undefined }),
    ],
    validation_status: 'unvalidated',
  }),
  [34],
);

// 4. 存在 pending / running / validating 进行中任务时仅返回进行中任务并屏蔽历史失败与历史完成
assert.equal(isActiveImport(makeJob({ status: 'pending' })), true);
assert.equal(isActiveImport(makeJob({ status: 'running' })), true);
assert.equal(isActiveImport(makeJob({ status: 'validating' })), true);
assert.equal(isActiveImport(makeJob({ status: 'completed' })), false);
assert.equal(isActiveImport(makeJob({ status: 'failed' })), false);

assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({ id: 41, status: 'failed', error: '历史错误', updated_at: '2026-01-03T07:00:00Z' }),
      makeJob({ id: 42, status: 'completed', updated_at: '2026-01-03T08:00:00Z' }),
      makeJob({ id: 43, status: 'pending', progress: 0, updated_at: '2026-01-03T09:00:00Z' }),
      makeJob({ id: 44, status: 'running', progress: 45, updated_at: '2026-01-03T09:01:00Z' }),
      makeJob({ id: 45, status: 'validating', progress: 100, updated_at: '2026-01-03T09:02:00Z' }),
    ],
    validation_status: 'failed',
  }),
  [45, 44, 43],
);

// 5. 失败后模型校验通过（validation_status === 'passed' 且 validated_at >= jobTime）返回空数组屏蔽过时失败
assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({
        id: 51,
        status: 'failed',
        error: '旧下载失败',
        created_at: '2026-01-04T09:00:00Z',
        updated_at: '2026-01-04T09:05:00Z',
      }),
    ],
    validation_status: 'passed',
    validated_at: '2026-01-04T09:10:00Z',
  }),
  [],
);

// 边界：validated_at 与失败任务时间完全相等时也隐藏过时失败
assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({
        id: 52,
        status: 'failed',
        error: '同秒失败',
        updated_at: '2026-01-04T09:10:00Z',
      }),
    ],
    validation_status: 'passed',
    validated_at: '2026-01-04T09:10:00Z',
  }),
  [],
);

// 边界：失败任务无有效时间戳但模型包校验已通过且 validated_at 有效时隐藏过时失败
assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({
        id: 53,
        status: 'failed',
        error: '无时间戳历史失败',
        created_at: null,
        updated_at: null,
      }),
    ],
    validation_status: 'passed',
    validated_at: '2026-01-04T09:10:00Z',
  }),
  [],
);

// 6. 已有旧通过校验但新发起的导入任务在更晚时间失败（validated_at < jobTime）仍保留展示该最新失败
const newerFailureAfterPassed = Array.from(getVisibleImportJobs({
  import_jobs: [
    makeJob({
      id: 61,
      status: 'completed',
      artifact_id: 201,
      updated_at: '2026-01-05T08:00:00Z',
    }),
    makeJob({
      id: 62,
      status: 'failed',
      error: '新平台制品下载失败',
      created_at: '2026-01-05T10:00:00Z',
      updated_at: '2026-01-05T10:01:00Z',
    }),
  ],
  validation_status: 'passed',
  validated_at: '2026-01-05T08:05:00Z',
}));
assert.deepEqual(newerFailureAfterPassed.map((job) => job.id), [62]);
assert.equal(newerFailureAfterPassed[0].error, '新平台制品下载失败');

// 补充：validation_status 为 passed 但 validated_at 无效/缺失时，不误隐藏失败
assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({
        id: 63,
        status: 'failed',
        error: '校验时间缺失',
        updated_at: '2026-01-05T10:01:00Z',
      }),
    ],
    validation_status: 'passed',
    validated_at: null,
  }),
  [63],
);

// 7. updated_at 缺失时回退 created_at 排序（AC1：历史失败 + 最新成功）
assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({ id: 71, status: 'failed', error: '旧失败', created_at: '2026-01-06T08:00:00Z', updated_at: undefined }),
      makeJob({ id: 72, status: 'completed', created_at: '2026-01-06T09:00:00Z', updated_at: undefined }),
    ],
    validation_status: 'unvalidated',
  }),
  [72],
);

// 8. 非法时间字符串（Date.parse -> NaN）应回退按 ID 降序，不得抛错
assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({ id: 81, status: 'failed', error: 'err-81', created_at: 'not-a-date', updated_at: 'not-a-date' }),
      makeJob({ id: 82, status: 'failed', error: 'err-82', created_at: 'not-a-date', updated_at: 'not-a-date' }),
    ],
    validation_status: 'failed',
  }),
  [82],
);

// 9. 非法 validated_at 不得误隐藏最新失败（仅有效时间才可屏蔽）
assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({ id: 91, status: 'failed', error: 'err-91', updated_at: '2026-01-07T10:00:00Z' }),
    ],
    validation_status: 'passed',
    validated_at: 'invalid-timestamp',
  }),
  [91],
);

// 10. validation_status 非 passed（failed / unvalidated）时忽略 validated_at，仍展示最新失败
for (const status of ['failed', 'unvalidated', undefined]) {
  assert.deepEqual(
    visibleIds({
      import_jobs: [
        makeJob({ id: 101, status: 'failed', error: 'err-101', updated_at: '2026-01-08T10:00:00Z' }),
      ],
      validation_status: status,
      validated_at: '2026-01-08T11:00:00Z',
    }),
    [101],
    `validation_status=${String(status)} 时不应屏蔽最新失败`,
  );
}

// 11. 多个进行中任务：按时间降序，同时间按 ID 降序（AC2 实时进度展示顺序）
assert.deepEqual(
  visibleIds({
    import_jobs: [
      makeJob({ id: 111, status: 'running', progress: 10, updated_at: '2026-01-09T10:00:00Z' }),
      makeJob({ id: 112, status: 'pending', progress: 0, updated_at: '2026-01-09T10:00:00Z' }),
      makeJob({ id: 113, status: 'validating', progress: 100, updated_at: '2026-01-09T10:05:00Z' }),
    ],
    validation_status: 'unvalidated',
  }),
  [113, 112, 111],
);

// 12. 返回值必须是新数组，且进行中分支同样不得修改入参
const activeInput = [
  makeJob({ id: 121, status: 'failed', updated_at: '2026-01-10T08:00:00Z' }),
  makeJob({ id: 122, status: 'running', progress: 30, updated_at: '2026-01-10T09:00:00Z' }),
];
const activeResult = getVisibleImportJobs({ import_jobs: activeInput, validation_status: 'failed' });
assert.notEqual(activeResult, activeInput, '返回值不得与入参数组共享引用');
assert.deepEqual(activeInput.map((job) => job.id), [121, 122], '进行中分支不得修改入参数组顺序');
assert.deepEqual(Array.from(activeResult, (job) => job.id), [122]);

// 13. import_jobs 为 null / 非数组时安全返回空数组
assert.deepEqual(visibleIds({ import_jobs: null }), []);
assert.deepEqual(visibleIds({ import_jobs: undefined }), []);
assert.deepEqual(visibleIds({}), []);

console.log('ReID import job visibility tests passed (all scenarios verified)');
