import React, { useState, useEffect } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import axios from 'axios';
import { API_BASE } from '../lib/api';
import { Card, CardContent } from '../components/ui/Card';
import { Button } from '../components/ui/Button';
import { Spinner } from '../components/ui/Spinner';
import { Download, ArrowLeft, CheckCircle2, XCircle, Loader2 } from 'lucide-react';
import EvaluationReportView from '../components/evaluation/EvaluationReportView';
import DatasetAssessmentView from '../components/evaluation/DatasetAssessmentView';
import { releaseStatusMeta } from '../lib/evaluationPresentation.mjs';

interface DatasetInfo {
  id: number;
  name: string;
  row_count: number;
  column_count: number;
  source_type: string;
  created_at: string;
  prompt?: string;
}

interface JobInfo {
  id: number;
  status: string;       // Backend returns uppercase: COMPLETED, FAILED, RUNNING, PENDING
  current_step: string;
  error_message?: string;
  evaluation_report?: Record<string, any> | null;
  evaluation_status?: string;
  acceptance_status?: string;
  policy_configured?: boolean | null;
  release_status?: string;
  eligible_for_release?: boolean;
  release_reason?: string;
}

/** Normalize backend uppercase enum → lowercase for safe comparisons */
const normalizeStatus = (s?: string) => (s ?? '').toLowerCase();

const DatasetDetail: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [dataset, setDataset] = useState<DatasetInfo | null>(null);
  const [job, setJob] = useState<JobInfo | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isDownloading, setIsDownloading] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!id) return;
    const load = async () => {
      setIsLoading(true);
      setError('');
      try {
        const token = localStorage.getItem('token');
        const headers = { Authorization: `Bearer ${token}` };

        const [dataRes, jobRes] = await Promise.allSettled([
          axios.get(`${API_BASE}/api/datasets/${id}`, { headers }),
          axios.get(`${API_BASE}/api/jobs/by-dataset/${id}`, { headers }),
        ]);

        if (dataRes.status === 'fulfilled') {
          setDataset(dataRes.value.data);
        } else {
          setError("Dataset not found or you don't have permission to view it.");
        }

        if (jobRes.status === 'fulfilled') {
          setJob(jobRes.value.data);
        }
      } finally {
        setIsLoading(false);
      }
    };
    load();
  }, [id]);

  // Poll job status while running / pending
  useEffect(() => {
    if (!job) return;
    const st = normalizeStatus(job.status);
    if (st === 'completed' || st === 'failed' || st === 'cancelled') return;

    const interval = setInterval(async () => {
      try {
        const token = localStorage.getItem('token');
        const res = await axios.get(`${API_BASE}/api/jobs/${job.id}`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        setJob(res.data);
        const s = normalizeStatus(res.data.status);
        if (s === 'completed' || s === 'failed' || s === 'cancelled') {
          clearInterval(interval);
        }
      } catch { /* ignore transient errors */ }
    }, 3000);
    return () => clearInterval(interval);
  }, [job]);

  const handleDownload = async (inspectionOnly = false) => {
    if (!job || normalizeStatus(job.status) !== 'completed') return;
    setIsDownloading(true);
    try {
      const token = localStorage.getItem('token');
      const query = inspectionOnly ? '?allow_unapproved=true' : '';
      const res = await axios.get(`${API_BASE}/api/jobs/${job.id}/download${query}`, {
        responseType: 'blob',
        headers: { Authorization: `Bearer ${token}` },
      });
      const url = window.URL.createObjectURL(new Blob([res.data]));
      const link = document.createElement('a');
      link.href = url;
      const suffix = inspectionOnly ? '_unapproved_inspection' : '';
      link.setAttribute('download', `${(dataset?.name || 'dataset').replace(/[^a-z0-9]/gi, '_')}${suffix}.csv`);
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } catch (err: any) {
      alert(err.response?.data?.detail?.message || err.response?.data?.detail || 'Unable to download file. Please try again or contact support if the issue persists.');
    } finally {
      setIsDownloading(false);
    }
  };

  const handleDelete = async () => {
    const st = normalizeStatus(job?.status);
    if (st === 'running' || st === 'pending') {
      alert('Cannot delete dataset with active generation. Please cancel or wait for the job to complete first.');
      return;
    }

    if (!confirm(`Are you sure you want to delete "${dataset?.name || 'this dataset'}"? This action cannot be undone.`)) {
      return;
    }

    setIsDeleting(true);
    try {
      const token = localStorage.getItem('token');
      await axios.delete(`${API_BASE}/api/datasets/${id}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      navigate('/app/history');
    } catch (err: any) {
      alert(err.response?.data?.detail || 'Unable to delete dataset. Please try again.');
      setIsDeleting(false);
    }
  };

  if (isLoading) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: '60vh' }}>
        <Spinner size="lg" />
      </div>
    );
  }

  if (error || !dataset) {
    return (
      <div style={{ padding: '2rem', maxWidth: '640px', margin: '0 auto' }}>
        <Button variant="ghost" onClick={() => navigate('/app/history')} style={{ marginBottom: '1.5rem', display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
          <ArrowLeft size={16} /> Back to History
        </Button>
        <div style={{
          padding: '1.5rem', backgroundColor: 'rgba(239, 68, 68, 0.08)',
          border: '1px solid rgba(239, 68, 68, 0.2)', borderRadius: 'var(--radius-md)',
          color: 'var(--error-color)', fontSize: '0.875rem',
        }}>
          {error || 'Dataset not found.'}
        </div>
      </div>
    );
  }

  const jobStatusLower = normalizeStatus(job?.status);
  const canDownload = jobStatusLower === 'completed';
  const isApproved = Boolean(job?.eligible_for_release);
  const isPolicyBlocked = canDownload && Boolean(job?.policy_configured) && !isApproved;
  const releaseMeta = releaseStatusMeta(job?.release_status, job?.policy_configured);
  const isActiveJob = jobStatusLower === 'running' || jobStatusLower === 'pending';
  const report = job?.evaluation_report;

  return (
    <div style={{ padding: '2rem', maxWidth: '800px', margin: '0 auto', display: 'flex', flexDirection: 'column', gap: '1.5rem' }}>
      {/* Back */}
      <button
        onClick={() => navigate('/app/history')}
        style={{ display: 'inline-flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.875rem', color: 'var(--text-secondary)', background: 'none', border: 'none', cursor: 'pointer', padding: 0 }}
      >
        <ArrowLeft size={16} /> Back to History
      </button>

      {/* Header */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: '1rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 600, color: 'var(--text-primary)', marginBottom: '0.25rem' }}>
            {dataset.name || 'Untitled Dataset'}
          </h1>
          <p style={{ color: 'var(--text-secondary)', fontSize: '0.875rem' }}>
            Created {new Date(dataset.created_at).toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric' })}
          </p>
        </div>
        <div style={{ display: 'flex', gap: '0.75rem' }}>
          <Button
            onClick={() => handleDownload(isPolicyBlocked)}
            disabled={!canDownload || isDownloading}
            variant={isApproved ? 'primary' : 'secondary'}
            style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', opacity: canDownload ? 1 : 0.5 }}
            title={
              !canDownload ? 'Dataset not ready for download'
                : isPolicyBlocked ? 'Blocked by policy — download for inspection only'
                  : isApproved ? 'Download policy-approved CSV'
                    : 'Download unapproved CSV (no policy configured)'
            }
          >
            {isDownloading ? <Spinner size="sm" /> : <Download size={16} />}
            {isDownloading ? 'Downloading...'
              : isPolicyBlocked ? 'Download (Inspection Only)'
                : isApproved ? 'Download Approved CSV'
                  : 'Download CSV (Unapproved)'}
          </Button>
          <Button
            onClick={handleDelete}
            variant="secondary"
            disabled={isDeleting || isActiveJob}
            style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', color: 'var(--error-color)' }}
            title={isActiveJob ? 'Cannot delete with active job' : 'Delete dataset'}
          >
            {isDeleting ? <Spinner size="sm" /> : 'Delete'}
          </Button>
        </div>
      </div>

      {/* Summary cards */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '1rem' }}>
        {[
          { label: 'Rows', value: (dataset.row_count || 0).toLocaleString() },
          { label: 'Columns', value: dataset.column_count ?? '—' },
          { label: 'Source', value: dataset.source_type === 'prompt' ? 'AI Prompt' : 'CSV Upload' },
          { label: 'Status', value: jobStatusLower ? (jobStatusLower.charAt(0).toUpperCase() + jobStatusLower.slice(1)) : 'Unknown' },
        ].map((item) => (
          <Card key={item.label}>
            <CardContent style={{ padding: '1.25rem' }}>
              <p style={{ fontSize: '0.75rem', color: 'var(--text-muted)', marginBottom: '0.375rem', textTransform: 'uppercase', letterSpacing: '0.05em' }}>{item.label}</p>
              <p style={{ fontSize: '1.25rem', fontWeight: 600, color: 'var(--text-primary)' }}>{item.value}</p>
            </CardContent>
          </Card>
        ))}
      </div>

      {/* Job status banner */}
      {job && (
        <Card>
          <CardContent style={{ padding: '1.5rem' }}>
            <h3 style={{ fontSize: '1rem', fontWeight: 500, color: 'var(--text-primary)', marginBottom: '1rem' }}>Generation Status</h3>
            {isActiveJob ? (
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', color: 'var(--warning-color)', fontSize: '0.875rem' }}>
                <Loader2 size={18} style={{ animation: 'spin 1s linear infinite' }} />
                {jobStatusLower === 'pending' ? 'Queued for processing...' : `Generating: ${job.current_step.replace(/_/g, ' ')}...`}
              </div>
            ) : jobStatusLower === 'completed' ? (
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', color: isApproved ? 'var(--success-color)' : releaseMeta.color, fontSize: '0.875rem' }}>
                {isApproved ? <CheckCircle2 size={18} /> : <XCircle size={18} />}
                <span>
                  {isApproved
                    ? 'Generation completed and artifact passed the configured quality policy (Approved for release).'
                    : `Generation completed — ${releaseMeta.label}. ${job.release_reason || 'Artifact is not quality-approved.'}`}
                </span>
              </div>
            ) : (
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', color: 'var(--error-color)', fontSize: '0.875rem' }}>
                <XCircle size={18} />
                {job.error_message || 'Generation failed. Please try generating again.'}
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* Dataset Intelligence & Qualification */}
      <DatasetAssessmentView datasetId={dataset.id} />

      {/* Evaluation report */}
      {report && (
        <EvaluationReportView report={report} />
      )}
      {!report && jobStatusLower === 'completed' && (
        <Card><CardContent style={{ padding: '1rem' }}>
          <strong>Evaluation status: </strong>{job?.evaluation_status || 'UNKNOWN'}
          <p style={{ marginBottom: 0 }}>The generated artifact is available, but no evaluation report was stored.</p>
        </CardContent></Card>
      )}

      {/* Prompt */}
      {dataset.prompt && (
        <Card>
          <CardContent style={{ padding: '1.5rem' }}>
            <h3 style={{ fontSize: '1rem', fontWeight: 500, color: 'var(--text-primary)', marginBottom: '0.75rem' }}>Generation Prompt</h3>
            <p style={{ fontSize: '0.875rem', color: 'var(--text-secondary)', lineHeight: 1.7 }}>{dataset.prompt}</p>
          </CardContent>
        </Card>
      )}
    </div>
  );
};

export default DatasetDetail;
