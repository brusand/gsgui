import React, { useState } from 'react';
import type { Strategy } from '../types/api';
import { apiClient } from '../services/api-v2';
import './StrategySelectionDialog.css';

interface StrategySelectionDialogProps {
  isOpen: boolean;
  strategies: Strategy[];
  selectedCount: number;
  onConfirm: (strategy: string) => void;
  onCancel: () => void;
  onStrategiesChanged?: () => void;
}

const StrategySelectionDialog: React.FC<StrategySelectionDialogProps> = ({
  isOpen,
  strategies,
  selectedCount,
  onConfirm,
  onCancel,
  onStrategiesChanged
}) => {
  const [selectedStrategy, setSelectedStrategy] = useState<string>('');
  const [message, setMessage] = useState<{ text: string; error?: boolean } | null>(null);
  const [busy, setBusy] = useState(false);

  if (!isOpen) return null;

  // Les instances Stratégie+ (modele__profil__challenge) sont propres à un challenge : on ne liste que les modèles
  const templates = strategies.filter(s => !s.name.includes('__'));
  const instanceCount = strategies.length - templates.length;

  const errorText = (e: any) => e?.response?.data?.detail || e?.message || String(e);

  const handleDelete = async (name: string) => {
    if (!window.confirm(`Supprimer définitivement la stratégie « ${name} » de strategies.ini ?`)) return;
    setBusy(true);
    setMessage(null);
    try {
      await apiClient.deleteTemplate(name, true);
      if (selectedStrategy === name) setSelectedStrategy('');
      setMessage({ text: `🗑️ « ${name} » supprimée` });
      onStrategiesChanged?.();
    } catch (e: any) {
      setMessage({ text: `❌ ${errorText(e)}`, error: true });
    } finally {
      setBusy(false);
    }
  };

  const handlePurge = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const r = await apiClient.purgeStrategyInstances();
      setMessage({ text: r.removed.length
        ? `🧹 ${r.removed.length} instance(s) supprimée(s)${r.kept_in_use.length ? `, ${r.kept_in_use.length} gardée(s) car en cours` : ''}`
        : '🧹 Rien à nettoyer' });
      onStrategiesChanged?.();
    } catch (e: any) {
      setMessage({ text: `❌ ${errorText(e)}`, error: true });
    } finally {
      setBusy(false);
    }
  };

  const handleConfirm = () => {
    if (selectedStrategy) {
      onConfirm(selectedStrategy);
      setSelectedStrategy(''); // Reset pour la prochaine fois
    }
  };

  const handleCancel = () => {
    setSelectedStrategy('');
    onCancel();
  };

  return (
    <div className="dialog-overlay">
      <div className="dialog-content strategy-dialog">
        <div className="dialog-header">
          <h3>📅 Choix de stratégie</h3>
          <button 
            className="dialog-close" 
            onClick={handleCancel}
            aria-label="Fermer"
          >
            ×
          </button>
        </div>

        <div className="dialog-body">
          <p className="dialog-info">
            Sélectionnez la stratégie à appliquer aux <strong>{selectedCount}</strong> challenge(s) sélectionné(s) :
          </p>

          <div className="strategy-list">
            {templates.map((strategy) => (
              <label key={strategy.name} className="strategy-option">
                <input
                  type="radio"
                  name="strategy"
                  value={strategy.name}
                  checked={selectedStrategy === strategy.name}
                  onChange={(e) => setSelectedStrategy(e.target.value)}
                />
                <div className="strategy-details">
                  <div className="strategy-name">{strategy.name}</div>
                  <div className="strategy-description">{strategy.description}</div>
                </div>
                <button
                  type="button"
                  className="strategy-delete-btn"
                  title={`Supprimer « ${strategy.name} »`}
                  disabled={busy}
                  onClick={(e) => { e.preventDefault(); e.stopPropagation(); handleDelete(strategy.name); }}
                >
                  🗑️
                </button>
              </label>
            ))}
          </div>

          {message && (
            <div className={`strategy-message${message.error ? ' error' : ''}`}>{message.text}</div>
          )}

          {templates.length === 0 && (
            <div className="no-strategies">
              <p>❌ Aucune stratégie disponible</p>
              <p>Vérifiez que le backend est démarré et que les stratégies sont configurées.</p>
            </div>
          )}
        </div>

        <div className="dialog-footer">
          <button
            className="btn btn-secondary strategy-purge-btn"
            onClick={handlePurge}
            disabled={busy}
            title="Supprimer les instances Stratégie+ qui ne servent plus (sauvegarde automatique du fichier)"
          >
            🧹 Ménage{instanceCount > 0 ? ` (${instanceCount} instance${instanceCount > 1 ? 's' : ''})` : ''}
          </button>
          <button 
            className="btn btn-secondary" 
            onClick={handleCancel}
          >
            Annuler
          </button>
          <button 
            className="btn btn-primary" 
            onClick={handleConfirm}
            disabled={!selectedStrategy}
          >
            Appliquer la stratégie
          </button>
        </div>
      </div>
    </div>
  );
};

export default StrategySelectionDialog;