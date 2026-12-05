import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { LiveWorkbench } from './live-workbench';
import './workbench.css';

createRoot(document.getElementById('root')!).render(
  <BrowserRouter>
    <LiveWorkbench />
  </BrowserRouter>,
);
