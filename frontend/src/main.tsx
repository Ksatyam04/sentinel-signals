import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { Workbench } from './workbench';
import './workbench.css';

createRoot(document.getElementById('root')!).render(
  <BrowserRouter>
    <Workbench mode="standalone" />
  </BrowserRouter>,
);
