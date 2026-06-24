import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'

// StrictMode intentionally omitted: its dev double-mount corrupts cytoscape's
// imperative canvas state (see GraphCanvas).
createRoot(document.getElementById('root')!).render(<App />)
