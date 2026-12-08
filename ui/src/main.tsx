import React from 'react';
import ReactDOM from 'react-dom/client';
import './styles.css';
import { App } from './App';
import { WebAuthGate } from './WebAuthGate';

ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
  <React.StrictMode>
    <WebAuthGate>
      <App />
    </WebAuthGate>
  </React.StrictMode>,
);
