import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { PetApp } from './PetApp';
import './pet.css';

const rootEl = document.getElementById('pet-root');
if (rootEl) {
  createRoot(rootEl).render(
    <StrictMode>
      <PetApp />
    </StrictMode>,
  );
}
