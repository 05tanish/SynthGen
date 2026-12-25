import axios from 'axios';

/**
 * Centralized API configuration.
 * Set VITE_API_BASE_URL in your .env file (or Vercel/Railway env vars) to override.
 *
 * IMPORTANT: the value must be a full URL, e.g.:
 * - Development: http://localhost:8000
 * - Production: https://your-backend.railway.app
 */

// Try multiple env variable names for compatibility
const _raw = (
  import.meta.env.VITE_API_BASE_URL ?? 
  import.meta.env.VITE_API_URL ?? 
  'http://localhost:8000'
).trim();

// Normalize: ensure protocol prefix so the URL is never treated as a relative path
const _withProtocol = _raw.startsWith('http://') || _raw.startsWith('https://')
  ? _raw
  : `https://${_raw}`;

// Strip trailing slash for consistent endpoint concatenation
export const API_BASE = _withProtocol.replace(/\/$/, '');

export interface DatasetRecord {
  id: number;
  name: string;
  row_count: number;
  column_count: number;
  source_type: string;
  created_at: string;
  prompt?: string;
}

/** Read every page from the authenticated dataset list endpoint. */
export async function fetchAllDatasets(headers?: Record<string, string>): Promise<DatasetRecord[]> {
  const pageSize = 100;
  const datasets: DatasetRecord[] = [];
  let skip = 0;

  while (true) {
    const response = await axios.get(`${API_BASE}/api/datasets/`, {
      params: { skip, limit: pageSize },
      headers,
    });
    if (!Array.isArray(response.data)) {
      throw new Error('The datasets endpoint returned an invalid response.');
    }

    const page = response.data as DatasetRecord[];
    datasets.push(...page);
    if (page.length < pageSize) return datasets;
    skip += page.length;
  }
}

// Log API base URL in development for debugging
if (import.meta.env.DEV) {
  console.log('API Base URL:', API_BASE);
}

// Set up global axios interceptor for authentication
axios.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error.response && error.response.status === 401) {
      // Clear token and redirect if unauthorized
      localStorage.removeItem('token');
      delete axios.defaults.headers.common['Authorization'];
      
      // Only redirect if not already on login page
      if (!window.location.pathname.includes('/login')) {
        window.location.href = '/login';
      }
    }
    return Promise.reject(error);
  }
);

// Set up request interceptor to add auth token
axios.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('token');
    if (token && config.headers) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => {
    return Promise.reject(error);
  }
);
