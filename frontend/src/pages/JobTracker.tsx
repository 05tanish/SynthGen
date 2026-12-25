import { useEffect, useState, useRef } from 'react';
import { useParams, Link } from 'react-router-dom';
import axios from 'axios';
import { Download, ArrowLeft, AlertTriangle, X } from 'lucide-react';
import { API_BASE } from '../lib/api';
import { Card, CardContent } from '../components/ui/Card';
import { Button } from '../components/ui/Button';
import EvaluationReportView from '../components/evaluation/EvaluationReportView';
import { releaseStatusMeta } from '../lib/evaluationPresentation.mjs';

interface Job {
  id: number;
  dataset_id: number;
  status: string;
  current_step: string;
  progress_percent?: number;  // NEW: Progress tracking
  error_message: string | null;
  evaluation_report: Record<string, any> | null;
  generation_status?: string;
  artifact_available?: boolean;
  evaluation_status?: string;
  acceptance_status?: string;
  policy_configured?: boolean | null;
  release_status?: string;
  eligible_for_release?: boolean;
  release_reason?: string;
  quality_accepted?: boolean | null;
  created_at: string;
}

export default function JobTracker() {
  const { jobId } = useParams<{ jobId: string }>();
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const pollingRef = useRef<number | null>(null);

  useEffect(() => {
    const fetchJob = async () => {
      try {
        const token = localStorage.getItem('token');
        const res = await axios.get(`${API_BASE}/api/jobs/${jobId}`, {
          headers: { Authorization: `Bearer ${token}` }
        });
        setJob(res.data);

        // Backend now returns lowercase status values (completed, failed, cancelled, running, pending)
        const st = String(res.data.status).toLowerCase();
        if (st === 'completed' || st === 'failed' || st === 'cancelled') {
          if (pollingRef.current) clearInterval(pollingRef.current);
        }
      } catch (err: any) {
        if (pollingRef.current) clearInterval(pollingRef.current);
        setError(err.response?.data?.detail || 'Failed to fetch generation status');
      }
    };

    fetchJob();
    pollingRef.current = window.setInterval(fetchJob, 2000);

    return () => {
      if (pollingRef.current) clearInterval(pollingRef.current);
    };
  }, [jobId]);

  const handleDownload = async (inspectionOnly = false) => {
    try {
      const token = localStorage.getItem('token');
      const query = inspectionOnly ? '?allow_unapproved=true' : '';
      const res = await axios.get(`${API_BASE}/api/jobs/${jobId}/download${query}`, {
        responseType: 'blob',
        headers: { Authorization: `Bearer ${token}` }
      });
      const url = window.URL.createObjectURL(new Blob([res.data]));
      const link = document.createElement('a');
      link.href = url;
      const suffix = inspectionOnly ? '_unapproved_inspection' : '_synthetic';
      link.setAttribute('download', `dataset_${job?.dataset_id}${suffix}.csv`);
      document.body.appendChild(link);
      link.click();
      link.remove();
    } catch (err: any) {
      console.error("Failed to download", err);
      const errorMsg = err.response?.data?.detail?.message || err.response?.data?.detail || "Unable to download file. Please try again.";
      alert(errorMsg);
    }
  };

  const handleCancel = async () => {
    if (!confirm('Are you sure you want to cancel this generation? This action cannot be undone.')) {
      return;
    }

    setCancelling(true);
    try {
      const token = localStorage.getItem('token');
      await axios.post(`${API_BASE}/api/jobs/${jobId}/cancel`, {}, {
        headers: { Authorization: `Bearer ${token}` }
      });
      // Refresh job status immediately
      const res = await axios.get(`${API_BASE}/api/jobs/${jobId}`, {
        headers: { Authorization: `Bearer ${token}` }
      });
      setJob(res.data);
    } catch (err: any) {
      console.error("Failed to cancel job", err);
      const errorMsg = err.response?.data?.detail || "Unable to cancel generation. Please try again.";
      alert(errorMsg);
    } finally {
      setCancelling(false);
    }
  };

  if (error) {
    return (
      <div className="flex flex-col items-center justify-center min-h-[50vh] gap-4">
        <AlertTriangle size={48} className="text-red-500" />
        <h2 className="text-xl">{error}</h2>
        <Link to="/app/dashboard">
          <Button variant="secondary">Back to Dashboard</Button>
        </Link>
      </div>
    );
  }

  if (!job) {
    return (
      <div className="flex flex-col items-center justify-center min-h-[50vh] gap-4">
        <div className="spinner spinner-lg"></div>
        <p className="text-gray-400">Loading generation status...</p>
      </div>
    );
  }

  // Backend now returns lowercase status values (completed, failed, cancelled, running, pending)
  const st = String(job.status ?? '').toLowerCase();
  const isComplete = st === 'completed';
  const isFailed = st === 'failed';
  const isCancelled = st === 'cancelled';
  const isRunning = st === 'running' || st === 'pending';
  const releaseMeta = releaseStatusMeta(job.release_status, job.policy_configured);
  const isApproved = Boolean(job.eligible_for_release);
  const isPolicyBlocked = isComplete && Boolean(job.policy_configured) && !isApproved;

  // Use progress_percent if available, otherwise calculate from steps
  let progressPercent = job.progress_percent || 0;

  if (!progressPercent && !isComplete && !isFailed && !isCancelled) {
    // Fallback: Map steps to approximate progress
    const stepsList = ['queued', 'loading_data', 'running_graph', 'finished'];
    const currentIndex = stepsList.indexOf(job.current_step);
    progressPercent = currentIndex >= 0 ? Math.max(5, (currentIndex / stepsList.length) * 100) : 5;
  }
  
  if (isComplete) progressPercent = 100;
  if (isFailed || isCancelled) progressPercent = 100;

  return (
    <div className="flex flex-col gap-6 max-w-4xl mx-auto w-full" style={{ padding: '2rem' }}>
      <div className="flex items-center gap-4">
        <Link to="/app/dashboard">
          <Button variant="ghost" size="sm"><ArrowLeft size={16} /></Button>
        </Link>
        <h1 style={{ margin: 0, fontSize: '1.5rem' }}>Generation Status</h1>
      </div>

      <Card>
        <CardContent className="flex flex-col gap-6" style={{ padding: '2rem' }}>
          
          <div className="flex justify-between items-end">
            <div>
              <div style={{ fontSize: '0.875rem', color: 'var(--text-secondary)', marginBottom: '0.25rem' }}>
                Job ID: {job.id} • Dataset ID: {job.dataset_id}
              </div>
              <h2 style={{ margin: 0, fontSize: '1.25rem' }}>
                {isComplete
                  ? (isApproved ? 'Generated & Approved for Release' : `Generated — ${releaseMeta.label}`)
                  : isFailed ? 'Generation Failed' : isCancelled ? 'Generation Cancelled' : 'Generating your dataset...'}
              </h2>
            </div>
            
            <div className="flex gap-2">
              {isRunning && (
                <Button onClick={handleCancel} variant="secondary" disabled={cancelling}>
                  <X size={16} className="mr-2" /> {cancelling ? 'Cancelling...' : 'Cancel Generation'}
                </Button>
              )}
              {isComplete && !isPolicyBlocked && (
                <Button onClick={() => handleDownload(false)} variant={isApproved ? 'primary' : 'secondary'}>
                  <Download size={16} className="mr-2" /> {isApproved ? 'Download Approved CSV' : 'Download CSV (Unapproved)'}
                </Button>
              )}
              {isPolicyBlocked && (
                <Button onClick={() => handleDownload(true)} variant="secondary">
                  <Download size={16} className="mr-2" /> Download (Inspection Only)
                </Button>
              )}
            </div>
          </div>

          <div style={{ width: '100%', height: '8px', backgroundColor: 'var(--bg-secondary)', borderRadius: '4px', overflow: 'hidden' }}>
            <div 
              style={{ 
                height: '100%', 
                width: `${progressPercent}%`, 
                backgroundColor: isFailed || isCancelled
                  ? 'var(--error-color)'
                  : isComplete
                    ? (isApproved ? 'var(--success-color)' : releaseMeta.color)
                    : 'var(--text-primary)',
                transition: 'width 0.5s ease'
              }} 
            />
          </div>

          {isComplete && !isApproved && (
            <div style={{ padding: '0.85rem 1rem', backgroundColor: releaseMeta.bg, color: releaseMeta.color, borderRadius: 'var(--radius-md)', fontSize: '0.875rem' }}>
              <strong>Release Gate — {releaseMeta.label}:</strong> {job.release_reason || 'This artifact has not been approved under an explicit quality policy.'}
            </div>
          )}

          {isRunning && (
            <div className="flex justify-between items-center" style={{ fontSize: '0.875rem', color: 'var(--text-secondary)' }}>
              <span>Current step: <strong>{job.current_step.replace(/_/g, ' ')}</strong></span>
              <div className="flex items-center gap-2">
                <span>{progressPercent}%</span>
                <div className="spinner spinner-sm" /> Processing
              </div>
            </div>
          )}

          {isFailed && (
            <div style={{ padding: '1rem', backgroundColor: 'rgba(239, 68, 68, 0.1)', color: 'var(--error-color)', borderRadius: 'var(--radius-md)' }}>
              <strong>Generation Failed:</strong> {job.error_message || 'An error occurred during generation. Please try again.'}
            </div>
          )}
          
          {isCancelled && (
            <div style={{ padding: '1rem', backgroundColor: 'rgba(245, 158, 11, 0.1)', color: 'var(--warning-color)', borderRadius: 'var(--radius-md)' }}>
              <strong>Cancelled:</strong> {job.error_message || 'This generation was cancelled by the user.'}
            </div>
          )}

        </CardContent>
      </Card>

      {job.evaluation_report && <div className="mt-4"><EvaluationReportView report={job.evaluation_report} /></div>}
      {isComplete && !job.evaluation_report && (
        <Card><CardContent style={{ padding: '1rem' }}>
          <strong>Evaluation status: </strong>{job.evaluation_status || 'UNKNOWN'}
          <p style={{ marginBottom: 0 }}>The artifact is available, but no evaluation report is available.</p>
        </CardContent></Card>
      )}
    </div>
  );
}
