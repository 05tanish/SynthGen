import React, { useState, useEffect } from 'react';
import { useNavigate, useLocation } from 'react-router-dom';
import { UploadCloud, FileText, Sparkles, X, CheckCircle2, Loader2, Database, FolderOpen } from 'lucide-react';
import axios from 'axios';
import { API_BASE } from '../lib/api';
import { Button } from '../components/ui/Button';
import { Card, CardContent } from '../components/ui/Card';
import { Input } from '../components/ui/Input';

type Mode = 'prompt' | 'dataset' | 'benchmark' | 'workspace';

interface BenchmarkItem {
  benchmark_id: string;
  name: string;
  source: string;
  dataset_identifier: string;
  original_url: string;
  license: string;
  citation: string;
  version: string;
  description: string;
  target_column: string | null;
  task_type: string | null;
  expected_rows: number | null;
  expected_columns: number | null;
  cached: boolean;
  evaluation_compatible: boolean;
}

interface WorkspaceDataset {
  id: number;
  name: string;
  source_type: string;
  row_count: number;
  column_count: number;
  schema_json?: Record<string, any> | null;
}

const GENERATION_STEPS = [
  { key: 'queued', label: 'Request queued' },
  { key: 'loading_data', label: 'Loading data' },
  { key: 'running_graph', label: 'Generating synthetic records' },
  { key: 'saving_results', label: 'Finalizing dataset' },
];

type GenerationStatus = 'idle' | 'running' | 'completed' | 'failed' | 'timeout';

const Generate: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const navState = location.state as { prompt?: string; name?: string } | null;

  const [mode, setMode] = useState<Mode>(navState?.prompt ? 'prompt' : 'prompt');
  const [file, setFile] = useState<File | null>(null);
  const [prompt, setPrompt] = useState(navState?.prompt || '');
  const [rows, setRows] = useState(500);
  const [format, setFormat] = useState('CSV');
  const [evaluationTarget, setEvaluationTarget] = useState('');
  const [evaluationTask, setEvaluationTask] = useState('');
  const [evaluationMode, setEvaluationMode] = useState('strict_validation');
  const [acceptancePolicy, setAcceptancePolicy] = useState('none');
  // User-uploaded reference provenance metadata
  const [datasetName, setDatasetName] = useState('');
  const [datasetDescription, setDatasetDescription] = useState('');
  const [datasetPurpose, setDatasetPurpose] = useState('');
  const [provenanceDeclaration, setProvenanceDeclaration] = useState('unknown_provenance');
  const [datasetRole, setDatasetRole] = useState('reference');
  const [evaluationPermission, setEvaluationPermission] = useState(true);
  // Public benchmark registry state
  const [benchmarks, setBenchmarks] = useState<BenchmarkItem[]>([]);
  const [selectedBenchmarkId, setSelectedBenchmarkId] = useState('');
  const [benchmarkQuery, setBenchmarkQuery] = useState('');
  // Existing workspace datasets state
  const [workspaceDatasets, setWorkspaceDatasets] = useState<WorkspaceDataset[]>([]);
  const [selectedWorkspaceId, setSelectedWorkspaceId] = useState<number | null>(null);
  const [workspaceQuery, setWorkspaceQuery] = useState('');
  // Optional independent public benchmark evaluation inside prompt-only mode
  const [promptBenchEnabled, setPromptBenchEnabled] = useState(false);
  const [promptBenchId, setPromptBenchId] = useState('');
  const [promptBenchTarget, setPromptBenchTarget] = useState('');
  const [promptBenchMappingText, setPromptBenchMappingText] = useState('');
  const [genStatus, setGenStatus] = useState<GenerationStatus>('idle');
  const [error, setError] = useState('');
  const [jobId, setJobId] = useState<number | null>(null);
  const [jobStep, setJobStep] = useState<string>('');

  // Load benchmark catalog & workspace datasets on demand
  useEffect(() => {
    const token = localStorage.getItem('token');
    if (!token) return;
    const headers = { Authorization: `Bearer ${token}` };
    if ((mode === 'benchmark' || (mode === 'prompt' && promptBenchEnabled)) && benchmarks.length === 0) {
      axios.get(`${API_BASE}/api/datasets/benchmarks`, { headers })
        .then((res) => setBenchmarks(res.data?.benchmarks || []))
        .catch(() => setError('Unable to load public benchmark catalog.'));
    }
    if (mode === 'workspace' && workspaceDatasets.length === 0) {
      axios.get(`${API_BASE}/api/datasets/`, { headers })
        .then((res) => setWorkspaceDatasets(res.data || []))
        .catch(() => setError('Unable to load workspace datasets.'));
    }
  }, [mode, promptBenchEnabled, benchmarks.length, workspaceDatasets.length]);

  // Poll job status
  useEffect(() => {
    if (!jobId || genStatus !== 'running') return;

    const startTime = Date.now();
    const TIMEOUT_MS = 12 * 60 * 1000; // 12 min hard stop

    const interval = setInterval(async () => {
      try {
        const token = localStorage.getItem('token');
        const res = await axios.get(`${API_BASE}/api/jobs/${jobId}`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        const { status, current_step } = res.data;

        console.log(`[Poll] job ${jobId} status=${status} step=${current_step}`);
        setJobStep(current_step || '');

        // Backend now returns lowercase status values (completed, failed, cancelled, running, pending)
        const st = String(status).toLowerCase();

        if (st === 'completed') {
          clearInterval(interval);
          setGenStatus('completed');
          return;
        }

        if (st === 'failed' || st === 'cancelled') {
          clearInterval(interval);
          setError(res.data.error_message || 'Generation failed. Please try again.');
          setGenStatus('failed');
          return;
        }

        if (Date.now() - startTime > TIMEOUT_MS) {
          clearInterval(interval);
          setError('Generation timed out after 12 minutes. Please try again with a smaller dataset.');
          setGenStatus('timeout');
        }
      } catch (err: any) {
        console.error('[Poll] error:', err);
        // On auth failure (401/403), stop polling and prompt user to log in again
        if (err?.response?.status === 401 || err?.response?.status === 403) {
          clearInterval(interval);
          setError('Session expired. Please log in again.');
          setGenStatus('failed');
        }
      }
    }, 2000);

    return () => clearInterval(interval);
  }, [jobId, genStatus]);

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files?.[0]) { setFile(e.target.files[0]); setError(''); }
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    if (e.dataTransfer.files?.[0]) { setFile(e.dataTransfer.files[0]); setError(''); }
  };

  const handleGenerate = async () => {
    if (mode === 'dataset' && !file) { setError('Please upload a CSV file.'); return; }
    if (mode === 'dataset' && !evaluationPermission) { setError('Please confirm permission to use this dataset for evaluation.'); return; }
    if (mode === 'prompt' && !prompt.trim()) { setError('Please describe the dataset you want to generate.'); return; }
    if (mode === 'benchmark' && !selectedBenchmarkId) { setError('Please select a public benchmark dataset.'); return; }
    if (mode === 'workspace' && !selectedWorkspaceId) { setError('Please select an existing workspace dataset.'); return; }

    setGenStatus('running');
    setError('');
    setJobStep('');

    try {
      const token = localStorage.getItem('token');
      const headers = { Authorization: `Bearer ${token}` };
      axios.defaults.headers.common['Authorization'] = `Bearer ${token}`;

      let newJobId: number;

      if (mode === 'dataset') {
        const formData = new FormData();
        formData.append('file', file as File);
        let generationPrompt = prompt.trim();
        if (!generationPrompt.toLowerCase().includes('generate') || !generationPrompt.match(/\d+\s*rows?/i)) {
          generationPrompt = `Generate exactly ${rows} rows based on this dataset. ${generationPrompt}`.trim();
        }
        formData.append('prompt', generationPrompt);
        if (datasetName.trim()) formData.append('dataset_name', datasetName.trim());
        if (datasetDescription.trim()) formData.append('description', datasetDescription.trim());
        if (datasetPurpose.trim()) formData.append('dataset_purpose', datasetPurpose.trim());
        formData.append('dataset_role', datasetRole);
        formData.append('provenance_declaration', provenanceDeclaration);
        formData.append('evaluation_permission', String(evaluationPermission));
        if (evaluationTarget.trim()) formData.append('evaluation_target', evaluationTarget.trim());
        if (evaluationTask) formData.append('evaluation_task', evaluationTask);
        formData.append('evaluation_mode', evaluationMode);
        if (acceptancePolicy && acceptancePolicy !== 'none') formData.append('acceptance_policy', acceptancePolicy);
        const uploadRes = await axios.post(`${API_BASE}/api/datasets/upload`, formData, { headers });
        const datasetId = uploadRes.data.id;
        const genRes = await axios.post(`${API_BASE}/api/datasets/${datasetId}/generate`, null, { headers });
        newJobId = genRes.data.job_id;
      } else if (mode === 'benchmark') {
        const importRes = await axios.post(
          `${API_BASE}/api/datasets/benchmarks/${selectedBenchmarkId}/import`,
          {
            evaluation_mode: evaluationMode,
            acceptance_policy: acceptancePolicy !== 'none' ? acceptancePolicy : null,
            validation_size: 0.1,
            test_size: 0.2,
            prompt: prompt.trim() || null,
          },
          { headers },
        );
        const genRes = await axios.post(`${API_BASE}/api/datasets/${importRes.data.id}/generate`, null, { headers });
        newJobId = genRes.data.job_id;
      } else if (mode === 'workspace') {
        const genRes = await axios.post(
          `${API_BASE}/api/datasets/${selectedWorkspaceId}/generate`,
          {
            prompt: prompt.trim() || null,
            evaluation_target: evaluationTarget.trim() || null,
            evaluation_task: evaluationTask || null,
            evaluation_mode: evaluationMode,
            acceptance_policy: acceptancePolicy !== 'none' ? acceptancePolicy : null,
          },
          { headers },
        );
        newJobId = genRes.data.job_id;
      } else {
        let parsedBenchMapping: Record<string, string> | null = null;
        if (promptBenchEnabled && promptBenchMappingText.trim()) {
          parsedBenchMapping = {};
          for (const pair of promptBenchMappingText.split(',')) {
            const [bCol, sCol] = pair.split('=').map((x) => x.trim());
            if (bCol && sCol) parsedBenchMapping[bCol] = sCol;
          }
        }
        const genRes = await axios.post(`${API_BASE}/api/datasets/generate-from-prompt`, {
          prompt: prompt.trim(),
          row_count: rows,
          format,
          evaluation_target: evaluationTarget.trim() || null,
          evaluation_task: evaluationTask || null,
          evaluation_mode: evaluationMode,
          acceptance_policy: acceptancePolicy !== 'none' ? acceptancePolicy : null,
          benchmark_evaluation_enabled: promptBenchEnabled && Boolean(promptBenchId),
          benchmark_id: promptBenchEnabled ? (promptBenchId || null) : null,
          benchmark_target_column: promptBenchEnabled ? (promptBenchTarget.trim() || null) : null,
          benchmark_feature_mapping: parsedBenchMapping,
        }, { headers });
        newJobId = genRes.data.job_id;
      }

      setJobId(newJobId);
      setJobStep('queued');
    } catch (err: any) {
      const detail = err.response?.data?.detail || 'Unable to start generation. Please try again.';
      setError(detail);
      setGenStatus('idle');
    }
  };

  const activeStepIndex = GENERATION_STEPS.findIndex(s => s.key === jobStep);

  // ─── Running screen ───────────────────────────────────────────────────────
  if (genStatus === 'running') {
    return (
      <div style={{
        display: 'flex', flexDirection: 'column', alignItems: 'center',
        justifyContent: 'center', minHeight: '60vh', gap: '2rem', padding: '2rem',
        backgroundColor: 'var(--bg-primary)'
      }}>
        <Loader2 size={64} color="var(--text-primary)" style={{ animation: 'spin 1.2s linear infinite' }} />
        <div style={{ textAlign: 'center' }}>
          <h2 style={{ fontSize: '1.375rem', fontWeight: 600, color: 'var(--text-primary)', marginBottom: '0.5rem' }}>
            Generating dataset...
          </h2>
          <p style={{ color: 'var(--text-secondary)', fontSize: '0.875rem' }}>
            This may take a minute. Please don't close this page.
          </p>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem', width: '100%', maxWidth: '340px' }}>
          {GENERATION_STEPS.map((s, i) => {
            const isDone = activeStepIndex > i;
            const isActive = activeStepIndex === i;
            return (
              <div key={s.key} style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
                <div style={{
                  width: '20px', height: '20px', borderRadius: '50%', flexShrink: 0,
                  display: 'flex', alignItems: 'center', justifyContent: 'center',
                  backgroundColor: isDone ? 'var(--success-color)' : isActive ? 'var(--text-primary)' : 'var(--bg-tertiary)',
                  border: `1px solid ${isDone ? 'var(--success-color)' : isActive ? 'var(--text-primary)' : 'var(--border-subtle)'}`,
                }}>
                  {isDone && <CheckCircle2 size={12} color="white" />}
                  {isActive && <Loader2 size={12} color="var(--bg-primary)" style={{ animation: 'spin 1s linear infinite' }} />}
                </div>
                <span style={{
                  fontSize: '0.875rem',
                  color: isDone || isActive ? 'var(--text-primary)' : 'var(--text-muted)',
                  fontWeight: isActive ? 500 : 400,
                }}>
                  {s.label}
                </span>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  // ─── Success screen ───────────────────────────────────────────────────────
  if (genStatus === 'completed') {
    return (
      <div style={{
        display: 'flex', flexDirection: 'column', alignItems: 'center',
        justifyContent: 'center', minHeight: '60vh', gap: '2rem', padding: '2rem',
        backgroundColor: 'var(--bg-primary)'
      }}>
        <CheckCircle2 size={56} color="var(--success-color)" />
        <div style={{ textAlign: 'center' }}>
          <h2 style={{ fontSize: '1.375rem', fontWeight: 600, color: 'var(--text-primary)', marginBottom: '0.5rem' }}>
            Dataset ready!
          </h2>
          <p style={{ color: 'var(--text-secondary)', fontSize: '0.875rem', marginBottom: '1.5rem' }}>
            Your synthetic dataset has been generated successfully.
          </p>
          <div style={{ display: 'flex', gap: '0.75rem', justifyContent: 'center' }}>
            <Button onClick={() => navigate(`/app/jobs/${jobId}`)}>View Results</Button>
            <Button variant="secondary" onClick={() => {
              setGenStatus('idle'); setJobId(null);
              setFile(null); setPrompt(''); setJobStep('');
            }}>Generate Another</Button>
          </div>
        </div>
      </div>
    );
  }

  // ─── Failed / Timeout screen ──────────────────────────────────────────────
  if (genStatus === 'failed' || genStatus === 'timeout') {
    return (
      <div style={{
        display: 'flex', flexDirection: 'column', alignItems: 'center',
        justifyContent: 'center', minHeight: '60vh', gap: '2rem', padding: '2rem',
        backgroundColor: 'var(--bg-primary)'
      }}>
        <div style={{
          padding: '1rem', backgroundColor: 'rgba(239, 68, 68, 0.08)',
          border: '1px solid rgba(239, 68, 68, 0.2)', color: 'var(--error-color)',
          borderRadius: 'var(--radius-md)', fontSize: '0.9375rem', maxWidth: '480px', textAlign: 'center',
        }}>
          {error || 'Generation failed. Please try again.'}
        </div>
        <Button variant="secondary" onClick={() => {
          setGenStatus('idle'); setJobId(null);
          setFile(null); setPrompt(''); setJobStep(''); setError('');
        }}>Try Again</Button>
      </div>
    );
  }


  // ─── Template prompts ─────────────────────────────────────────────────────────
  const templates = [
    { label: 'Customer data', prompt: 'Generate a customer dataset with first name, last name, email, phone, country, registration date, and lifetime value.' },
    { label: 'E-commerce orders', prompt: 'Generate e-commerce transaction records with order ID, product name, category, price, quantity, date, and customer email.' },
    { label: 'Employee records', prompt: 'Generate employee records with name, department, job title, hire date, salary, and performance rating.' },
    { label: 'Healthcare patients', prompt: 'Generate patient records with patient ID, age, gender, diagnosis, medication, visit date, and doctor name.' },
  ];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.5rem', maxWidth: '720px', margin: '0 auto', padding: '2rem' }}>
      <div>
        <h1 style={{ fontSize: '1.75rem', fontWeight: 600, marginBottom: '0.375rem', color: 'var(--text-primary)' }}>
          Generate Dataset
        </h1>
        <p style={{ color: 'var(--text-secondary)', fontSize: '0.9375rem' }}>
          Describe what you need, or upload a reference CSV to generate synthetic variations.
        </p>
      </div>

      {error && (
        <div style={{
          padding: '0.875rem 1rem',
          backgroundColor: 'rgba(239, 68, 68, 0.08)',
          border: '1px solid rgba(239, 68, 68, 0.2)',
          color: 'var(--error-color)', fontSize: '0.875rem',
          borderRadius: 'var(--radius-md)', lineHeight: 1.5,
        }}>
          {error}
        </div>
      )}

      {/* Mode selector */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(155px, 1fr))', gap: '0.75rem' }}>
        <ModeCard
          active={mode === 'prompt'}
          onClick={() => setMode('prompt')}
          icon={<Sparkles size={20} />}
          title="From prompt"
          desc="LLM seed (not real-world data)"
        />
        <ModeCard
          active={mode === 'dataset'}
          onClick={() => setMode('dataset')}
          icon={<UploadCloud size={20} />}
          title="Upload reference"
          desc="CSV, XLSX, JSON, or Parquet"
        />
        <ModeCard
          active={mode === 'benchmark'}
          onClick={() => setMode('benchmark')}
          icon={<Database size={20} />}
          title="Public benchmark"
          desc="Curated UCI & OpenML datasets"
        />
        <ModeCard
          active={mode === 'workspace'}
          onClick={() => setMode('workspace')}
          icon={<FolderOpen size={20} />}
          title="Workspace dataset"
          desc="Reuse an existing dataset"
        />
      </div>

      {/* Public benchmark registry selector */}
      {mode === 'benchmark' && (
        <Card>
          <CardContent style={{ padding: '1.5rem', display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
            <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 500 }}>Curated public benchmark datasets</h3>
            <p style={{ margin: 0, fontSize: '0.8125rem', color: 'var(--text-secondary)' }}>
              Verified public sources with documented licenses, citations, checksums, and strict 3-way split isolation. Optional for ordinary workflows.
            </p>
            <Input
              label="Search benchmarks"
              type="text"
              value={benchmarkQuery}
              onChange={(e) => setBenchmarkQuery(e.target.value)}
              placeholder="Filter by name, provider (UCI, OpenML, World Bank), or task..."
            />
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem', maxHeight: '320px', overflowY: 'auto' }}>
              {benchmarks
                .filter((b) => {
                  const q = benchmarkQuery.trim().toLowerCase();
                  if (!q) return true;
                  return `${b.name} ${b.source} ${b.description} ${b.task_type || ''} ${b.license}`.toLowerCase().includes(q);
                })
                .map((b) => {
                const active = selectedBenchmarkId === b.benchmark_id;
                return (
                  <div
                    key={b.benchmark_id}
                    onClick={() => {
                      setSelectedBenchmarkId(b.benchmark_id);
                      if (b.target_column) setEvaluationTarget(b.target_column);
                      if (b.task_type) setEvaluationTask(b.task_type);
                      setError('');
                    }}
                    style={{
                      padding: '0.875rem',
                      borderRadius: 'var(--radius-md)',
                      cursor: 'pointer',
                      border: `1px solid ${active ? 'var(--border-focus)' : 'var(--border-subtle)'}`,
                      backgroundColor: active ? 'var(--surface-active)' : 'var(--bg-secondary)',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.5rem' }}>
                      <strong style={{ fontSize: '0.9rem' }}>{b.name}</strong>
                      <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>
                        {b.source} • {b.license} {b.cached ? '• Cached' : ''}
                      </span>
                    </div>
                    <p style={{ margin: '0.25rem 0', fontSize: '0.8rem', color: 'var(--text-secondary)' }}>{b.description}</p>
                    <p style={{ margin: 0, fontSize: '0.74rem', color: 'var(--text-muted)' }}>
                      ID: {b.dataset_identifier} • ~{b.expected_rows ?? '—'} rows × {b.expected_columns ?? '—'} cols • Target: {b.target_column || '—'} ({b.task_type || '—'})
                    </p>
                  </div>
                );
              })}
            </div>
          </CardContent>
        </Card>
      )}

      {/* Existing workspace dataset selector */}
      {mode === 'workspace' && (
        <Card>
          <CardContent style={{ padding: '1.5rem', display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
            <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 500 }}>Select an existing workspace dataset</h3>
            <p style={{ margin: 0, fontSize: '0.8125rem', color: 'var(--text-secondary)' }}>
              Reuse a previously uploaded or imported dataset without re-uploading. The original reference file is never overwritten.
            </p>
            {workspaceDatasets.length === 0 ? (
              <p style={{ fontSize: '0.85rem', color: 'var(--text-muted)' }}>No datasets in your workspace yet.</p>
            ) : (
              <>
                <Input
                  label="Search workspace datasets"
                  type="text"
                  value={workspaceQuery}
                  onChange={(e) => setWorkspaceQuery(e.target.value)}
                  placeholder="Filter by dataset name or source..."
                />
                <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem', maxHeight: '280px', overflowY: 'auto' }}>
                {workspaceDatasets
                  .filter((d) => {
                    const q = workspaceQuery.trim().toLowerCase();
                    if (!q) return true;
                    return `${d.name} ${d.source_type}`.toLowerCase().includes(q);
                  })
                  .map((d) => {
                  const active = selectedWorkspaceId === d.id;
                  const prov = d.schema_json?.provenance || {};
                  return (
                    <div
                      key={d.id}
                      onClick={() => { setSelectedWorkspaceId(d.id); setError(''); }}
                      style={{
                        padding: '0.75rem',
                        borderRadius: 'var(--radius-md)',
                        cursor: 'pointer',
                        border: `1px solid ${active ? 'var(--border-focus)' : 'var(--border-subtle)'}`,
                        backgroundColor: active ? 'var(--surface-active)' : 'var(--bg-secondary)',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem' }}>
                        <strong style={{ fontSize: '0.88rem' }}>{d.name}</strong>
                        <span style={{ fontSize: '0.74rem', color: 'var(--text-muted)' }}>
                          #{d.id} • {d.source_type}
                        </span>
                      </div>
                      <p style={{ margin: '0.2rem 0 0', fontSize: '0.75rem', color: 'var(--text-secondary)' }}>
                        {d.row_count.toLocaleString()} rows × {d.column_count} cols • Origin: {prov.origin || d.source_type} • License: {prov.license || 'User-declared'}
                      </p>
                    </div>
                  );
                })}
                </div>
              </>
            )}
          </CardContent>
        </Card>
      )}

      {/* Prompt input */}
      {mode === 'prompt' && (
        <Card>
          <CardContent style={{ padding: '1.5rem', display: 'flex', flexDirection: 'column', gap: '1rem' }}>
            <div>
              <label style={{ fontSize: '0.875rem', fontWeight: 500, color: 'var(--text-primary)', display: 'block', marginBottom: '0.5rem' }}>
                Dataset description
              </label>
              <textarea
                className="input-control"
                style={{ minHeight: '120px', resize: 'vertical', lineHeight: 1.6 }}
                placeholder="e.g. Generate 500 rows of customer data including first name, last name, email, country, and lifetime value..."
                value={prompt}
                onChange={(e) => { setPrompt(e.target.value); setError(''); }}
              />
            </div>

            {/* Quick templates */}
            <div>
              <p style={{ fontSize: '0.8125rem', color: 'var(--text-muted)', marginBottom: '0.5rem' }}>
                Quick templates:
              </p>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem' }}>
                {templates.map((t) => (
                  <button
                    key={t.label}
                    onClick={() => setPrompt(t.prompt)}
                    style={{
                      padding: '0.25rem 0.75rem', fontSize: '0.8125rem', fontWeight: 500,
                      borderRadius: '999px', border: '1px solid var(--border-subtle)',
                      backgroundColor: 'var(--bg-secondary)', color: 'var(--text-secondary)',
                      cursor: 'pointer', transition: 'all 0.15s',
                    }}
                    onMouseEnter={e => { (e.target as HTMLButtonElement).style.borderColor = 'var(--border-strong)'; (e.target as HTMLButtonElement).style.color = 'var(--text-primary)'; }}
                    onMouseLeave={e => { (e.target as HTMLButtonElement).style.borderColor = 'var(--border-subtle)'; (e.target as HTMLButtonElement).style.color = 'var(--text-secondary)'; }}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
            </div>
            {/* Optional Independent Public Benchmark Evaluation */}
            <div style={{ paddingTop: '0.75rem', borderTop: '1px solid var(--border-subtle)', display: 'flex', flexDirection: 'column', gap: '0.65rem' }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.85rem', fontWeight: 500, cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={promptBenchEnabled}
                  onChange={(e) => setPromptBenchEnabled(e.target.checked)}
                />
                Independent Benchmark Evaluation (optional)
              </label>
              <p style={{ margin: 0, fontSize: '0.76rem', color: 'var(--text-secondary)' }}>
                Optionally evaluate the generated synthetic dataset against an independently sourced public benchmark from our registry. The benchmark is never used to generate the seed or train SDV; incompatible datasets return <code>NOT_EVALUATED</code>.
              </p>
              {promptBenchEnabled && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '0.6rem', padding: '0.75rem', borderRadius: 'var(--radius-md)', backgroundColor: 'var(--bg-secondary)', border: '1px solid var(--border-subtle)' }}>
                  <select
                    className="input-control"
                    value={promptBenchId}
                    onChange={(e) => {
                      const id = e.target.value;
                      setPromptBenchId(id);
                      const spec = benchmarks.find((b) => b.benchmark_id === id);
                      setPromptBenchTarget(spec?.target_column || '');
                    }}
                  >
                    <option value="">Select a public benchmark...</option>
                    {benchmarks.filter((b) => b.evaluation_compatible !== false).map((b) => (
                      <option key={b.benchmark_id} value={b.benchmark_id}>
                        {b.name} — {b.source} ({b.task_type || 'no task'}, target: {b.target_column || 'none'})
                      </option>
                    ))}
                  </select>
                  {promptBenchId && (() => {
                    const spec = benchmarks.find((b) => b.benchmark_id === promptBenchId);
                    if (!spec) return null;
                    return (
                      <div style={{ fontSize: '0.75rem', color: 'var(--text-secondary)', lineHeight: 1.5 }}>
                        <div><strong>{spec.name}</strong> ({spec.source}, v{spec.version}) — License: <strong>{spec.license}</strong></div>
                        <div>{spec.description}</div>
                        <div>Target: <code>{spec.target_column || 'none'}</code> • Task: <strong>{spec.task_type || 'unspecified'}</strong></div>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Citation: {spec.citation}</div>
                      </div>
                    );
                  })()}
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '0.5rem' }}>
                    <Input
                      label="Benchmark target column (confirm)"
                      type="text"
                      value={promptBenchTarget}
                      onChange={(e) => setPromptBenchTarget(e.target.value)}
                      placeholder="e.g. class or quality"
                    />
                    <Input
                      label="Feature/target mapping (optional)"
                      type="text"
                      value={promptBenchMappingText}
                      onChange={(e) => setPromptBenchMappingText(e.target.value)}
                      placeholder="bench_col=synth_col, ..."
                    />
                  </div>
                </div>
              )}
            </div>
          </CardContent>
        </Card>
      )}

      {/* File upload */}
      {mode === 'dataset' && (
        <>
          <Card>
            <CardContent style={{ padding: '1.5rem' }}>
              <div
                style={{
                  border: `2px dashed ${file ? 'var(--border-focus)' : 'var(--border-subtle)'}`,
                  borderRadius: 'var(--radius-lg)',
                  padding: '2.5rem 1.5rem',
                  display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '0.75rem',
                  cursor: 'pointer', transition: 'border-color 0.15s',
                  backgroundColor: 'var(--bg-tertiary)',
                }}
                onDragOver={(e) => e.preventDefault()}
                onDrop={handleDrop}
                onClick={() => document.getElementById('file-upload')?.click()}
              >
                <input id="file-upload" type="file" accept=".csv,.xlsx,.xls,.json,.parquet" onChange={handleFileChange} style={{ display: 'none' }} />
                {file ? (
                  <div style={{ display: 'flex', alignItems: 'center', gap: '1rem' }}>
                    <FileText size={32} color="var(--info-color)" />
                    <div>
                      <p style={{ fontWeight: 500, color: 'var(--text-primary)', fontSize: '0.9375rem' }}>{file.name}</p>
                      <p style={{ color: 'var(--text-muted)', fontSize: '0.8125rem' }}>{(file.size / 1024).toFixed(1)} KB</p>
                    </div>
                    <button
                      onClick={(e) => { e.stopPropagation(); setFile(null); }}
                      style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'var(--text-muted)', padding: '0.25rem' }}
                    >
                      <X size={18} />
                    </button>
                  </div>
                ) : (
                  <>
                    <UploadCloud size={36} color="var(--text-muted)" />
                    <div style={{ textAlign: 'center' }}>
                      <p style={{ fontWeight: 500, color: 'var(--text-primary)', fontSize: '0.9375rem' }}>
                        Click or drag file to upload
                      </p>
                      <p style={{ color: 'var(--text-muted)', fontSize: '0.8125rem', marginTop: '0.25rem' }}>
                        CSV, XLSX, JSON, Parquet — max 100 MB
                      </p>
                    </div>
                  </>
                )}
              </div>
            </CardContent>
          </Card>

          {file && (
            <Card>
              <CardContent style={{ padding: '1.5rem' }}>
                <div>
                  <label style={{ fontSize: '0.875rem', fontWeight: 500, color: 'var(--text-primary)', display: 'block', marginBottom: '0.5rem' }}>
                    Instructions (optional)
                  </label>
                  <textarea
                    className="input-control"
                    style={{ minHeight: '80px', resize: 'vertical', lineHeight: 1.6 }}
                    placeholder={`e.g. Generate exactly ${rows} rows based on the uploaded dataset. Focus on realistic variations...`}
                    value={prompt}
                    onChange={(e) => { setPrompt(e.target.value); setError(''); }}
                  />
                  <p style={{ fontSize: '0.8125rem', color: 'var(--text-muted)', marginTop: '0.5rem' }}>
                    Add custom instructions for generation, or specify "Generate exactly [number] rows" to override the default.
                  </p>
                </div>
                <div style={{ marginTop: '1rem', paddingTop: '1rem', borderTop: '1px solid var(--border-subtle)', display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
                  <p style={{ margin: 0, fontSize: '0.8125rem', color: 'var(--text-secondary)' }}>
                    <strong>Reference dataset provenance</strong> — User-uploaded files are recorded as user-declared, not independently verified.
                  </p>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
                    <Input label="Dataset name (optional)" type="text" value={datasetName} onChange={(e) => setDatasetName(e.target.value)} placeholder={file.name} />
                    <Input label="Purpose (optional)" type="text" value={datasetPurpose} onChange={(e) => setDatasetPurpose(e.target.value)} placeholder="e.g. ML testing, analytics" />
                  </div>
                  <Input label="Description (optional)" type="text" value={datasetDescription} onChange={(e) => setDatasetDescription(e.target.value)} placeholder="Brief summary of columns and collection context" />
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.375rem' }}>
                      <label className="input-label">Dataset role</label>
                      <select className="input-control" value={datasetRole} onChange={(e) => setDatasetRole(e.target.value)}>
                        <option value="reference">Reference dataset</option>
                        <option value="training">Training dataset</option>
                        <option value="validation">Validation dataset</option>
                        <option value="benchmark">Benchmark dataset</option>
                        <option value="unknown_provenance">Unknown provenance</option>
                      </select>
                    </div>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.375rem' }}>
                      <label className="input-label">Source declaration</label>
                      <select className="input-control" value={provenanceDeclaration} onChange={(e) => setProvenanceDeclaration(e.target.value)}>
                        <option value="unknown_provenance">Unknown / unverified</option>
                        <option value="internal_anonymized_sample">Internal sample (user-declared)</option>
                        <option value="public_open_data">Public open data (user-declared)</option>
                        <option value="synthetic_prior">Prior synthetic data</option>
                      </select>
                    </div>
                  </div>
                  <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.8125rem', color: 'var(--text-secondary)', cursor: 'pointer' }}>
                    <input type="checkbox" checked={evaluationPermission} onChange={(e) => setEvaluationPermission(e.target.checked)} />
                    I confirm permission to use this dataset for synthetic generation and evaluation.
                  </label>
                </div>
              </CardContent>
            </Card>
          )}
        </>
      )}

      {/* Settings */}
      <Card>
        <CardContent style={{ padding: '1.5rem', display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          <h3 style={{ fontSize: '1rem', fontWeight: 500, color: 'var(--text-primary)', margin: 0 }}>
            Output settings
          </h3>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '1rem' }}>
            <Input
              label="Number of rows"
              type="number"
              value={rows}
              onChange={(e) => setRows(Math.max(1, parseInt(e.target.value) || 100))}
              min={1}
              max={100000}
            />
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.375rem' }}>
              <label className="input-label">Export format</label>
              <select
                className="input-control"
                value={format}
                onChange={(e) => setFormat(e.target.value)}
              >
                <option value="CSV">CSV</option>
                <option value="JSON">JSON (coming soon)</option>
              </select>
            </div>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '1rem' }}>
            <Input
              label="Evaluation target (optional)"
              type="text"
              value={evaluationTarget}
              onChange={(e) => setEvaluationTarget(e.target.value)}
              placeholder="e.g. churned"
            />
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.375rem' }}>
              <label className="input-label">Prediction task (optional)</label>
              <select className="input-control" value={evaluationTask} onChange={(e) => setEvaluationTask(e.target.value)}>
                <option value="">Not configured</option>
                <option value="classification">Classification</option>
                <option value="regression">Regression</option>
              </select>
            </div>
          </div>
          <p style={{ margin: 0, color: 'var(--text-muted)', fontSize: '0.8125rem' }}>
            ML utility is reported as unavailable until both fields identify a prediction task.
          </p>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '1rem' }}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.375rem' }}>
              <label className="input-label">Evaluation mode</label>
              <select className="input-control" value={evaluationMode} onChange={(e) => setEvaluationMode(e.target.value)}>
                <option value="strict_validation">Strict validation (split before training)</option>
                <option value="standard_reference">Standard reference comparison</option>
              </select>
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.375rem' }}>
              <label className="input-label">Acceptance policy (optional)</label>
              <select className="input-control" value={acceptancePolicy} onChange={(e) => setAcceptancePolicy(e.target.value)}>
                <option value="none">No policy (report only)</option>
                <option value="general">General</option>
                <option value="schema_conformance">Schema conformance</option>
                <option value="privacy_sensitive">Privacy sensitive</option>
                <option value="ml_development">ML development</option>
              </select>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Generate button */}
      <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
        <Button
          onClick={handleGenerate}
          disabled={
            mode === 'dataset'
              ? !file || !evaluationPermission
              : mode === 'benchmark'
                ? !selectedBenchmarkId
                : mode === 'workspace'
                  ? !selectedWorkspaceId
                  : !prompt.trim()
          }
          style={{ minWidth: '160px', height: '44px' }}
        >
          {mode === 'benchmark' ? 'Import & Generate' : `Generate ${rows.toLocaleString()} Rows`}
        </Button>
      </div>
    </div>
  );
};

const ModeCard: React.FC<{ active: boolean; onClick: () => void; icon: React.ReactNode; title: string; desc: string }> = ({ active, onClick, icon, title, desc }) => (
  <div
    onClick={onClick}
    style={{
      padding: '1.25rem', borderRadius: 'var(--radius-lg)', cursor: 'pointer',
      border: `1px solid ${active ? 'var(--border-focus)' : 'var(--border-subtle)'}`,
      backgroundColor: active ? 'var(--surface-active)' : 'var(--bg-secondary)',
      transition: 'all 0.15s',
    }}
  >
    <div style={{ color: 'var(--text-primary)', marginBottom: '0.5rem' }}>{icon}</div>
    <p style={{ fontSize: '0.9375rem', fontWeight: 500, color: 'var(--text-primary)', marginBottom: '0.25rem' }}>{title}</p>
    <p style={{ fontSize: '0.8125rem', color: 'var(--text-secondary)' }}>{desc}</p>
  </div>
);

export default Generate;
