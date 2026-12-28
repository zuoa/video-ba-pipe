import type { ReIdImportJob, ReIdModelBundle } from '@/services/api';

export type ReIdImportJobVisibilityBundle = Pick<
  ReIdModelBundle,
  'import_jobs' | 'validation_status' | 'validated_at'
>;

export function isActiveImport(job: ReIdImportJob): boolean {
  return job.status === 'pending' || job.status === 'running' || job.status === 'validating';
}

function parseTimestamp(value?: string | null): number | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? null : parsed;
}

function getJobTimestamp(job: ReIdImportJob): number | null {
  return parseTimestamp(job.updated_at ?? job.created_at);
}

function compareImportJobsDesc(a: ReIdImportJob, b: ReIdImportJob): number {
  const aTime = getJobTimestamp(a);
  const bTime = getJobTimestamp(b);
  if (aTime !== null && bTime !== null && aTime !== bTime) {
    return bTime - aTime;
  }
  return (b.id ?? 0) - (a.id ?? 0);
}

export function getVisibleImportJobs(
  bundle: ReIdImportJobVisibilityBundle | null | undefined,
): ReIdImportJob[] {
  if (!bundle?.import_jobs?.length) {
    return [];
  }

  const activeJobs = bundle.import_jobs.filter(isActiveImport).sort(compareImportJobsDesc);
  if (activeJobs.length > 0) {
    return activeJobs;
  }

  const sortedJobs = [...bundle.import_jobs].sort(compareImportJobsDesc);
  const latestJob = sortedJobs[0];
  if (!latestJob) {
    return [];
  }

  if (latestJob.status === 'completed') {
    return [latestJob];
  }

  if (latestJob.status === 'failed') {
    const validatedAtMs = bundle.validation_status === 'passed'
      ? parseTimestamp(bundle.validated_at)
      : null;
    if (validatedAtMs !== null) {
      const latestJobTimeMs = getJobTimestamp(latestJob);
      if (latestJobTimeMs === null || validatedAtMs >= latestJobTimeMs) {
        return [];
      }
    }
    return [latestJob];
  }

  return [latestJob];
}
