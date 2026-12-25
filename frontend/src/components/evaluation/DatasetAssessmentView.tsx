import React, { useState } from 'react';
import axios from 'axios';
import { API_BASE } from '../../lib/api';
import { Card, CardContent } from '../ui/Card';
import { Button } from '../ui/Button';
import { Spinner } from '../ui/Spinner';
import { componentStatusColor } from '../../lib/evaluationPresentation.mjs';

interface DatasetAssessmentViewProps {
  datasetId: number;
}

const statusColor = (status: string) => {
  if (status === 'READY' || status === 'COMPATIBLE') return 'var(--success-color)';
  if (status === 'UNSUITABLE' || status === 'INCOMPATIBLE') return 'var(--error-color)';
  return 'var(--warning-color)';
};

const DatasetAssessmentView: React.FC<DatasetAssessmentViewProps> = ({ datasetId }) => {
  const [data, setData] = useState<any | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const runAssessment = async () => {
    setLoading(true);
    setError('');
    try {
      const token = localStorage.getItem('token');
      const res = await axios.get(`${API_BASE}/api/datasets/${datasetId}/intelligence`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      setData(res.data);
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Unable to assess dataset intelligence.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <Card>
      <CardContent style={{ padding: '1.25rem', display: 'flex', flexDirection: 'column', gap: '0.85rem' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem' }}>
          <div>
            <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 500 }}>Dataset Intelligence & Qualification</h3>
            <p style={{ margin: '0.15rem 0 0', fontSize: '0.78rem', color: 'var(--text-secondary)' }}>
              Profiles quality, outliers, leakage signals, and generator compatibility without modifying the original dataset.
            </p>
          </div>
          <Button variant="secondary" size="sm" onClick={runAssessment} disabled={loading}>
            {loading ? <Spinner size="sm" /> : data ? 'Refresh Assessment' : 'Run Assessment'}
          </Button>
        </div>

        {error && <p style={{ margin: 0, color: 'var(--error-color)', fontSize: '0.82rem' }}>{error}</p>}

        {data && (
          <>
            <div style={{ display: 'flex', gap: '1rem', flexWrap: 'wrap', fontSize: '0.85rem' }}>
              <span>
                Qualification:{' '}
                <strong style={{ color: statusColor(data.qualification?.qualification_status) }}>
                  {data.qualification?.qualification_status}
                </strong>
              </span>
              <span>Missing cells: <strong>{((data.profile?.summary?.overall_missing_rate || 0) * 100).toFixed(1)}%</strong></span>
              <span>Duplicates: <strong>{((data.profile?.summary?.duplicate_rate || 0) * 100).toFixed(1)}%</strong></span>
              <span>Potential IDs: <strong>{data.profile?.summary?.potential_identifier_count ?? 0}</strong></span>
              <span>Leakage warnings: <strong>{data.profile?.summary?.leakage_warning_count ?? 0}</strong></span>
            </div>

            {Array.isArray(data.qualification?.warnings) && data.qualification.warnings.length > 0 && (
              <ul style={{ margin: 0, paddingLeft: '1.2rem', fontSize: '0.78rem', color: 'var(--text-secondary)' }}>
                {data.qualification.warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}
              </ul>
            )}

            {Array.isArray(data.qualification?.required_preparation) && data.qualification.required_preparation.length > 0 && (
              <div style={{ fontSize: '0.78rem', color: 'var(--text-secondary)' }}>
                <strong>Recommended preparation review: </strong>
                {data.qualification.required_preparation.join(', ')}
              </div>
            )}

            {Array.isArray(data.generator_compatibility) && (
              <div style={{ overflowX: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.78rem' }}>
                  <thead>
                    <tr style={{ borderBottom: '1px solid var(--border-subtle)', textAlign: 'left', color: 'var(--text-muted)' }}>
                      <th style={{ padding: '0.4rem' }}>Generator</th>
                      <th style={{ padding: '0.4rem' }}>Compatibility</th>
                      <th style={{ padding: '0.4rem' }}>Notes</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.generator_compatibility.map((g: any) => (
                      <tr key={g.generator} style={{ borderBottom: '1px solid var(--border-subtle)' }}>
                        <td style={{ padding: '0.4rem', fontWeight: 500 }}>{g.generator}</td>
                        <td style={{ padding: '0.4rem', fontWeight: 600, color: componentStatusColor(g.compatible ? 'COMPLETED' : 'FAILED') }}>
                          {g.status}
                        </td>
                        <td style={{ padding: '0.4rem', color: 'var(--text-secondary)' }}>
                          {[...(g.reasons || []), ...(g.warnings || [])].join(' ') || 'Compatible'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
};

export default DatasetAssessmentView;
