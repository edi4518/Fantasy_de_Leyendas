/**
 * @file squad-service.js
 * @description Servicio para guardar, validar y recuperar la plantilla, borrador pendiente y cooldowns del manager.
 * @exports { squadService }
 */

import { apiClient } from './api-client.js';

const ACTIVE_SQUAD_STORAGE_KEY = 'fantasy_active_squad';
const DRAFT_SQUAD_STORAGE_KEY = 'fantasy_squad_draft';
const COOLDOWNS_STORAGE_KEY = 'fantasy_squad_cooldowns';
const COOLDOWN_24H_SECONDS = 24 * 3600;

function normalizeTenSlots(players) {
  const arr = Array.isArray(players) ? [...players] : [];
  while (arr.length < 10) arr.push(null);
  return arr.slice(0, 10);
}

function formatCooldownTimer(totalSeconds) {
  const sec = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function parseTimestampMs(rawDate) {
  if (!rawDate) return null;
  if (typeof rawDate === 'number' && Number.isFinite(rawDate)) {
    return rawDate > 1e12 ? rawDate : rawDate * 1000;
  }
  const str = String(rawDate).trim();
  if (!str) return null;
  // Si el backend envía ISO naive sin zona horaria (ej. MySQL/TiDB UTC), interpretarlo como UTC
  const hasTz = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(str);
  const iso = hasTz ? str : `${str.replace(' ', 'T')}Z`;
  const parsed = Date.parse(iso);
  return Number.isNaN(parsed) ? null : parsed;
}

function formatCooldownShort(totalSeconds) {
  const totalMin = Math.max(1, Math.ceil((Number(totalSeconds) || 0) / 60));
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  if (h > 0 && m > 0) return `${h}h ${m}m`;
  if (h > 0) return `${h}h`;
  return `${m}m`;
}

export const squadService = {
  formatCooldownTimer,
  formatCooldownShort,

  saveCooldownsCache(cooldownsMap) {
    try {
      const payload = {
        syncedAt: Date.now(),
        cooldowns: cooldownsMap && typeof cooldownsMap === 'object' ? cooldownsMap : {}
      };
      localStorage.setItem(COOLDOWNS_STORAGE_KEY, JSON.stringify(payload));
    } catch (_) {}
  },

  getCooldownsCache() {
    try {
      const raw = localStorage.getItem(COOLDOWNS_STORAGE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      const map = parsed?.cooldowns;
      if (!map || typeof map !== 'object') return {};
      const elapsedSec = Math.max(0, Math.floor((Date.now() - Number(parsed.syncedAt || Date.now())) / 1000));
      const adjusted = {};
      Object.keys(map).forEach((key) => {
        const entry = map[key];
        if (!entry) return;
        const baseSec = entry.segundos_restantes !== undefined && entry.segundos_restantes !== null
          ? Number(entry.segundos_restantes)
          : (entry.horas_restantes ? Number(entry.horas_restantes) * 3600 : 0);
        const remSec = Math.max(0, Math.floor(baseSec - elapsedSec));
        if (remSec > 0) {
          adjusted[key] = {
            ...entry,
            segundos_restantes: remSec,
            horas_restantes: Math.max(1, Math.ceil(remSec / 3600))
          };
        }
      });
      return adjusted;
    } catch (_) {
      return {};
    }
  },

  /**
   * Evalúa si un futbolista tiene cooldown activo de 24 hs (ya sea desde el mapa `cooldowns`
   * devuelto por el backend o desde su timestamp `fecha_compra` / `adquirido_en`).
   */
  getPlayerCooldownInfo(player, cooldownsMap = null) {
    if (!player) {
      return { isBlocked: false, remainingSeconds: 0, hoursRemaining: 0, formatted: '00:00:00', shortLabel: '0m' };
    }
    const playerId = Number(player.id);
    const map = cooldownsMap && typeof cooldownsMap === 'object' ? cooldownsMap : this.getCooldownsCache();
    const cdInfo = map[playerId] || map[String(playerId)] || null;

    let remSec = 0;
    if (cdInfo) {
      if (cdInfo.segundos_restantes !== undefined && cdInfo.segundos_restantes !== null) {
        remSec = Math.max(remSec, Math.floor(Number(cdInfo.segundos_restantes) || 0));
      } else if (cdInfo.horas_restantes) {
        remSec = Math.max(remSec, Math.floor(Number(cdInfo.horas_restantes) * 3600));
      }
    }

    if (player.venta_segundos_restantes !== undefined && player.venta_segundos_restantes !== null) {
      remSec = Math.max(remSec, Math.floor(Number(player.venta_segundos_restantes) || 0));
    }

    const purchaseDate = player.fecha_compra || player.adquirido_en || player.purchased_at || null;
    if (purchaseDate) {
      const purchasedMs = parseTimestampMs(purchaseDate);
      if (purchasedMs !== null) {
        const elapsedSec = Math.floor((Date.now() - purchasedMs) / 1000);
        if (elapsedSec >= 0 && elapsedSec < COOLDOWN_24H_SECONDS) {
          remSec = Math.max(remSec, COOLDOWN_24H_SECONDS - elapsedSec);
        }
      }
    }

    return {
      isBlocked: remSec > 0,
      remainingSeconds: remSec,
      hoursRemaining: remSec > 0 ? Math.max(1, Math.ceil(remSec / 3600)) : 0,
      formatted: formatCooldownTimer(remSec),
      shortLabel: remSec > 0 ? formatCooldownShort(remSec) : '0m'
    };
  },

  /**
   * Guarda un borrador local con cambios pendientes (ej. 9/10 tras liberar un cupo en Alineación o Mercado)
   * para evitar que GET /api/squads/my-squad sobreescriba la venta antes de fichar el reemplazo.
   */
  saveDraftSquad(squad, { soldPlayerIds = null } = {}) {
    if (!squad || !Array.isArray(squad.players)) return null;
    const prevDraft = this.getDraftSquad();
    const mergedSoldIds = Array.isArray(soldPlayerIds)
      ? Array.from(new Set(soldPlayerIds.map((id) => Number(id)).filter((id) => Number.isFinite(id) && id > 0)))
      : (prevDraft?.soldPlayerIds || []);

    const normalizedSquad = {
      name: squad.name || 'Tu Equipo',
      formation: squad.formation || '1-2-2-1',
      players: normalizeTenSlots(squad.players)
    };
    const draftPayload = {
      dirty: true,
      hasPendingChanges: true,
      soldPlayerIds: mergedSoldIds,
      squad: normalizedSquad,
      updatedAt: Date.now()
    };
    try {
      localStorage.setItem(DRAFT_SQUAD_STORAGE_KEY, JSON.stringify(draftPayload));
      localStorage.setItem(ACTIVE_SQUAD_STORAGE_KEY, JSON.stringify(normalizedSquad));
      window.dispatchEvent(new CustomEvent('fantasy:squad-updated', { detail: normalizedSquad }));
    } catch (_) {}
    return draftPayload;
  },

  recordDraftSale(squad, soldPlayerId) {
    const prevDraft = this.getDraftSquad();
    const prevIds = Array.isArray(prevDraft?.soldPlayerIds) ? prevDraft.soldPlayerIds : [];
    const nextIds = soldPlayerId ? [...prevIds, Number(soldPlayerId)] : prevIds;
    return this.saveDraftSquad(squad, { soldPlayerIds: nextIds });
  },

  getDraftSoldCooldowns() {
    const draft = this.getDraftSquad();
    if (!draft || !Array.isArray(draft.soldPlayerIds) || draft.soldPlayerIds.length === 0) {
      return {};
    }
    const elapsedSec = Math.max(0, Math.floor((Date.now() - Number(draft.updatedAt || Date.now())) / 1000));
    const remSec = Math.max(0, COOLDOWN_24H_SECONDS - elapsedSec);
    if (remSec <= 0) return {};
    const result = {};
    draft.soldPlayerIds.forEach((pid) => {
      result[pid] = {
        player_id: pid,
        segundos_restantes: remSec,
        horas_restantes: Math.max(1, Math.ceil(remSec / 3600)),
        tiempo_restante: formatCooldownShort(remSec),
        energia: 100
      };
    });
    return result;
  },

  getDraftSquad() {
    try {
      const raw = localStorage.getItem(DRAFT_SQUAD_STORAGE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      const isDirty = parsed && (parsed.dirty === true || parsed.hasPendingChanges === true);
      if (!isDirty || !parsed.squad || !Array.isArray(parsed.squad.players)) {
        return null;
      }
      return {
        dirty: true,
        hasPendingChanges: true,
        soldPlayerIds: Array.isArray(parsed.soldPlayerIds) ? parsed.soldPlayerIds.map(Number).filter(Boolean) : [],
        squad: {
          name: parsed.squad.name || 'Tu Equipo',
          formation: parsed.squad.formation || '1-2-2-1',
          players: normalizeTenSlots(parsed.squad.players)
        },
        updatedAt: parsed.updatedAt || Date.now()
      };
    } catch (_) {
      return null;
    }
  },

  hasPendingDraft() {
    return this.getDraftSquad() !== null;
  },

  clearDraftSquad() {
    try {
      localStorage.removeItem(DRAFT_SQUAD_STORAGE_KEY);
    } catch (_) {}
  },

  async getMySquad() {
    try {
      const res = await apiClient.get('/squads/my-squad');
      const squadObj = res?.squad || res || {};
      const players = Array.isArray(squadObj.players)
        ? squadObj.players
        : (Array.isArray(res?.players) ? res.players : []);
      const cooldowns = res?.cooldowns || squadObj.cooldowns || {};
      this.saveCooldownsCache(cooldowns);

      return {
        ...squadObj,
        squad: squadObj,
        players,
        formation: squadObj.formation || res?.formation || '1-2-2-1',
        name: squadObj.name || res?.name || 'Tu Equipo',
        costo_total: Number(squadObj.costo_total ?? res?.costo_total ?? 0),
        presupuesto_disponible: Number(squadObj.presupuesto_disponible ?? res?.presupuesto_disponible ?? 150.0),
        cooldowns
      };
    } catch (err) {
      console.debug('[SquadService] Error al obtener plantilla del backend:', err.message);
      return {
        squad: null,
        players: [],
        formation: '1-2-2-1',
        name: 'Tu Equipo',
        costo_total: 0,
        presupuesto_disponible: 150.0,
        cooldowns: this.getCooldownsCache()
      };
    }
  },

  async saveSquad(squadPayload) {
    const res = await apiClient.post('/squads/save', squadPayload);
    // Solo limpiar el borrador pendiente cuando el servidor confirmó 200 OK
    this.clearDraftSquad();
    if (res && res.cooldowns) {
      this.saveCooldownsCache(res.cooldowns);
    }
    return res;
  }
};
