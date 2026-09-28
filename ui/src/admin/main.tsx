import React from 'react';
import ReactDOM from 'react-dom/client';
import { AdminApp, Login } from './AdminApp';
import './admin.css';
function initialToken() { const value = window.location.hash.startsWith('#token=') ? decodeURIComponent(window.location.hash.slice(7)) : ''; if (value) { window.history.replaceState({}, '', window.location.pathname + window.location.search); sessionStorage.setItem('personai-admin-token', value); return value; } return sessionStorage.getItem('personai-admin-token') || ''; }
function Root() { const [token, setToken] = React.useState(initialToken); const login = (value: string) => { sessionStorage.setItem('personai-admin-token', value); setToken(value); }; const logout = () => { sessionStorage.removeItem('personai-admin-token'); setToken(''); }; return token ? <AdminApp token={token} logout={logout} /> : <Login onLogin={login} />; }
ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(<React.StrictMode><Root /></React.StrictMode>);
