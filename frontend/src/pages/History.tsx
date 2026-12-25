import React, { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import axios from 'axios';
import { API_BASE } from '../lib/api';
import { Card } from '../components/ui/Card';
import { Button } from '../components/ui/Button';
import { Spinner } from '../components/ui/Spinner';
import { Download, Eye, RefreshCw, CheckCircle2, Clock, XCircle, Database, Trash2 } from 'lucide-react';
import { releaseStatusMeta } from '../lib/evaluationPresentation.mjs';

interface Dataset {
  id: number;
  name: string;
  row_count: number;
  column_count: number;
  source_type: string;
  created_at: string;
  prompt?: string;
}

interface JobSummary {
  id: number;
  status: string;       // Backend returns lowercase: completed, failed, running, pending
  current_step: string;
  release_status?: string;
  eligible_for_release?: boolean;
  policy_configured?: boolean | null;
  acceptance_status?: string;
}

/** Normalize backend uppercase enum → lowercase for safe comparisons */
const normalizeStatus = (s?: string) => (s ?? '').toLowerCase();

const STATUS_ICONS: Record<string, React.ReactNode> = {
  completed:  <CheckCircle2 size={14} color="var(--success-color)" />,
  failed:     <XCircle size={14} color="var(--error-color)" />,
  cancelled:  <XCircle size={14} color="var(--text-muted)" />,
  running:    <Spinner size="sm" />,
  pending:    <Clock size={14} color="var(--warning-color)" />,
};

const STATUS_LABELS: Record<string, string> = {
  completed: 'Completed',
  failed:    'Failed',
  cancelled: 'Cancelled',
  running:   'Generating...',
  pending:   'Queued',
};

const History: React.FC = () => {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [jobMap, setJobMap] = useState<Record<number, JobSummary>>({});
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState('');
  const [downloadingId, setDownloadingId] = useState<number | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const navigate = useNavigate();

  const fetchHistory = async () => {
    setIsLoading(true);
    setError('');
    try {
      const token = localStorage.getItem('token');
      const headers = { Authorization: `Bearer ${token}` };

      const res = await axios.get(`${API_BASE}/api/datasets/`, { headers });
      const data: Dataset[] = res.data;
      setDatasets(data);

      // Fetch job status for each dataset in parallel
      const jobs: Record<number, JobSummary> = {};
      await Promise.allSettled(
        data.map(async (d) => {
          try {
            const jobRes = await axios.get(`${API_BASE}/api/jobs/by-dataset/${d.id}`, { headers });
            jobs[d.id] = jobRes.data;
          } catch { /* dataset may not have a job yet */ }
        })
      );
      setJobMap(jobs);
    } catch {
      setError('Failed to load generation history. Please refresh.');
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => { fetchHistory(); }, []);

  const handleDownload = async (datasetId: number) => {
    const job = jobMap[datasetId];
    if (!job || normalizeStatus(job.status) !== 'completed') return;
    setDownloadingId(datasetId);
    try {
      const token = localStorage.getItem('token');
      const allowInspection = Boolean(job.policy_configured) && !job.eligible_for_release;
      const query = allowInspection ? '?allow_unapproved=true' : '';
      const res = await axios.get(`${API_BASE}/api/jobs/${job.id}/download${query}`, {
        responseType: 'blob',
        headers: { Authorization: `Bearer ${token}` },
      });
      const url = window.URL.createObjectURL(new Blob([res.data]));
      const link = document.createElement('a');
      link.href = url;
      const dataset = datasets.find(d => d.id === datasetId);
      const suffix = allowInspection ? '_unapproved_inspection' : '';
      link.setAttribute('download', `${(dataset?.name || 'dataset').replace(/[^a-z0-9]/gi, '_')}${suffix}.csv`);
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } catch (err: any) {
      alert(err.response?.data?.detail?.message || err.response?.data?.detail || 'Unable to download dataset. Please try again.');
    } finally {
      setDownloadingId(null);
    }
  };

  const handleDelete = async (datasetId: number) => {
    const dataset = datasets.find(d => d.id === datasetId);
    const job = jobMap[datasetId];
    const st = normalizeStatus(job?.status);

    if (st === 'running' || st === 'pending') {
      alert('Cannot delete dataset with active generation. Please cancel or wait for the job to complete first.');
      return;
    }

    if (!confirm(`Are you sure you want to delete "${dataset?.name || 'this dataset'}"? This action cannot be undone.`)) {
      return;
    }

    setDeletingId(datasetId);
    try {
      const token = localStorage.getItem('token');
      await axios.delete(`${API_BASE}/api/datasets/${datasetId}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      setDatasets(prev => prev.filter(d => d.id !== datasetId));
      setJobMap(prev => {
        const next = { ...prev };
        delete next[datasetId];
        return next;
      });
    } catch (err: any) {
      alert(err.response?.data?.detail || 'Unable to delete dataset. Please try again.');
    } finally {
      setDeletingId(null);
    }
  };

  const sourceTypeLabel = (type: string) => {
    if (type === 'prompt') return 'AI Prompt';
    if (type === 'upload') return 'CSV Upload';
    return type;
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.5rem', padding: '2rem', maxWidth: '1000px', margin: '0 auto' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
        <div>
          <h1 style={{ fontSize: '1.75rem', fontWeight: 600, color: 'var(--text-primary)', marginBottom: '0.375rem' }}>
            Datasets
          </h1>
          <p style={{ color: 'var(--text-secondary)', fontSize: '0.9375rem' }}>
            Your generated synthetic datasets and generation history.
          </p>
        </div>
        <Button variant="secondary" onClick={fetchHistory} style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
          <RefreshCw size={15} /> Refresh
        </Button>
      </div>

      {error && (
        <div style={{
          padding: '0.875rem 1rem', backgroundColor: 'rgba(239, 68, 68, 0.08)',
          border: '1px solid rgba(239, 68, 68, 0.2)', color: 'var(--error-color)',
          fontSize: '0.875rem', borderRadius: 'var(--radius-md)',
        }}>
          {error}
        </div>
      )}

      <Card>
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.875rem' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--border-subtle)', backgroundColor: 'var(--bg-secondary)' }}>
                {['Name', 'Type', 'Rows', 'Columns', 'Status', 'Date', 'Actions'].map((h) => (
                  <th key={h} style={{ padding: '0.875rem 1rem', color: 'var(--text-muted)', fontWeight: 500, textAlign: 'left', whiteSpace: 'nowrap' }}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {isLoading ? (
                <tr>
                  <td colSpan={7} style={{ padding: '3rem', textAlign: 'center' }}>
                    <Spinner size="md" />
                  </td>
                </tr>
              ) : datasets.length === 0 ? (
                <tr>
                  <td colSpan={7}>
                    <div style={{ padding: '4rem 2rem', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '1rem', textAlign: 'center' }}>
                      <Database size={40} color="var(--border-strong)" />
                      <h3 style={{ color: 'var(--text-primary)', fontSize: '1.125rem' }}>No datasets yet</h3>
                      <p style={{ color: 'var(--text-secondary)', fontSize: '0.875rem' }}>Generate your first synthetic dataset to see it here.</p>
                      <Button onClick={() => navigate('/app/generate')} style={{ marginTop: '0.5rem' }}>Generate a Dataset</Button>
                    </div>
                  </td>
                </tr>
              ) : (
                datasets.map((d) => {
                  const job = jobMap[d.id];
                  // Normalize to lowercase for all comparisons
                  const st = normalizeStatus(job?.status);
                  const canDownload = st === 'completed';
                  const isDownloading = downloadingId === d.id;
                  const isDeleting = deletingId === d.id;
                  const hasActiveJob = st === 'running' || st === 'pending';

                  return (
                    <tr
                      key={d.id}
                      style={{ borderBottom: '1px solid var(--border-subtle)', transition: 'background-color 0.1s' }}
                      onMouseEnter={e => (e.currentTarget.style.backgroundColor = 'var(--surface-hover)')}
                      onMouseLeave={e => (e.currentTarget.style.backgroundColor = '')}
                    >
                      <td style={{ padding: '0.875rem 1rem', fontWeight: 500, color: 'var(--text-primary)', maxWidth: '220px' }}>
                        <span title={d.name} style={{ display: 'block', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {d.name || 'Untitled Dataset'}
                        </span>
                      </td>
                      <td style={{ padding: '0.875rem 1rem', color: 'var(--text-secondary)' }}>
                        {sourceTypeLabel(d.source_type)}
                      </td>
                      <td style={{ padding: '0.875rem 1rem', color: 'var(--text-secondary)' }}>
                        {(d.row_count || 0).toLocaleString()}
                      </td>
                      <td style={{ padding: '0.875rem 1rem', color: 'var(--text-secondary)' }}>
                        {d.column_count || '—'}
                      </td>
                      <td style={{ padding: '0.875rem 1rem' }}>
                        {job ? (
                          (() => {
                            const rMeta = releaseStatusMeta(job.release_status, job.policy_configured);
                            const approved = Boolean(job.eligible_for_release);
                            const color = st === 'completed'
                              ? (approved ? 'var(--success-color)' : rMeta.color)
                              : st === 'failed' || st === 'cancelled'
                                ? 'var(--error-color)'
                                : 'var(--warning-color)';
                            return (
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.375rem', fontSize: '0.8125rem', color }}>
                                {st === 'completed'
                                  ? (approved ? <CheckCircle2 size={14} color="var(--success-color)" /> : <Clock size={14} color={rMeta.color} />)
                                  : (STATUS_ICONS[st] || <Clock size={14} />)}
                                {st === 'completed' ? (approved ? 'Approved' : rMeta.label) : (STATUS_LABELS[st] || st)}
                              </span>
                            );
                          })()
                        ) : (
                          <span style={{ fontSize: '0.8125rem', color: 'var(--text-muted)' }}>—</span>
                        )}
                      </td>
                      <td style={{ padding: '0.875rem 1rem', color: 'var(--text-secondary)', whiteSpace: 'nowrap' }}>
                        {new Date(d.created_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })}
                      </td>
                      <td style={{ padding: '0.875rem 1rem' }}>
                        <div style={{ display: 'flex', gap: '0.5rem' }}>
                          <Button
                            variant="ghost" size="sm"
                            onClick={() => navigate(`/app/datasets/${d.id}`)}
                            title="View dataset"
                            style={{ padding: '0.375rem' }}
                          >
                            <Eye size={15} />
                          </Button>
                          <Button
                            variant="ghost" size="sm"
                            onClick={() => handleDownload(d.id)}
                            disabled={!canDownload || isDownloading}
                            title={canDownload ? 'Download CSV' : 'Not ready for download'}
                            style={{ padding: '0.375rem', opacity: canDownload ? 1 : 0.4 }}
                          >
                            {isDownloading ? <Spinner size="sm" /> : <Download size={15} />}
                          </Button>
                          <Button
                            variant="ghost" size="sm"
                            onClick={() => handleDelete(d.id)}
                            disabled={isDeleting || hasActiveJob}
                            title={hasActiveJob ? 'Cannot delete dataset with active job' : 'Delete dataset'}
                            style={{ padding: '0.375rem', opacity: (isDeleting || hasActiveJob) ? 0.4 : 1, color: 'var(--error-color)' }}
                          >
                            {isDeleting ? <Spinner size="sm" /> : <Trash2 size={15} />}
                          </Button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
};

export default History;
