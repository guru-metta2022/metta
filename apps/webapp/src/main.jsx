import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import SanghaRoom from './SanghaRoom';
import { ToastDialogProvider } from './components/ToastDialogContext';
import './index.css';

const isSanghaRoom = window.location.pathname.replace(/\/$/, '') === '/sangha';
ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    {isSanghaRoom ? <SanghaRoom /> : <ToastDialogProvider><App /></ToastDialogProvider>}
  </React.StrictMode>
);
