"""
Extended Strategy Executor
Supports new actions: submit, swap, boost, turbo (set_turbo)
Reads from strategies.ini format like [4photos]
"""

import re
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple, Any
from xmlrpc.client import boolean

from configobj import ConfigObj

# Import centralized paths - ABSOLUTE PATHS regardless of CWD
from app.utils.paths import STRATEGIES_INI_PATH_STR

from app.services.gurushots_api import GuruShotsAPI
from app.services.config_manager import config_manager
from app.websockets.connection_manager import connection_manager
from app.utils.logging_utils import get_strategy_logger
# Import des nouvelles fonctions hiérarchiques
try:
    from gs_backend import save_strategy_with_actions, update_action_status, check_and_cleanup_completed_strategies
except ImportError:
    print("⚠️ Could not import hierarchical functions from gs_backend")
    save_strategy_with_actions = None
    update_action_status = None
    check_and_cleanup_completed_strategies = None

# Import needed for WebSocket logging to frontend
try:
    from app.utils.logging_utils import log_and_broadcast
except ImportError:
    # Fallback si pas disponible
    def log_and_broadcast(message, level="info", profile_id=None, challenge_id=None, **kwargs):
        from datetime import datetime
        
        # Ajouter horodatage et profile_id au message
        timestamp = datetime.now().strftime("%H:%M:%S")
        if profile_id:
            formatted_message = f"[{timestamp}] [{profile_id}] {message}"
        else:
            formatted_message = f"[{timestamp}] {message}"
            
        logger.info(formatted_message)
        
        # Diffuser via WebSocket si possible
        try:
            import asyncio
            from app.websockets.connection_manager import connection_manager
            
            # Diffuser aux WebSockets par profil
            if profile_id:
                asyncio.create_task(connection_manager.notify_broadcast_log(
                    profile_id, level, formatted_message))
        except (ImportError, RuntimeError):
            # Si pas de WebSocket ou de loop actif, ignorer la diffusion
            pass
        
try:
    from app.utils.logging_utils import get_challenge_title_from_cache
except ImportError:
    def get_challenge_title_from_cache(challenge_id):
        return challenge_id

logger = logging.getLogger(__name__)  # Logger normal (désactivé)
strategy_logger = get_strategy_logger()  # Logger spécial pour actions importantes

class ExtendedStrategyExecutor:
    """
    Executor for extended strategies with new actions
    """
    
    def __init__(self):
        # Use absolute path from centralized paths module
        self.strategies_config = ConfigObj(STRATEGIES_INI_PATH_STR)
        self.active_executions = {}  # strategy_id -> execution context

    def reload_config(self):
        """Recharge la configuration des stratégies depuis le fichier strategies.ini"""
        try:
            logger.info("🔄 Rechargement de la configuration strategies.ini...")
            self.strategies_config = ConfigObj(STRATEGIES_INI_PATH_STR)
            logger.info(f"✅ Configuration rechargée: {len(self.strategies_config)} stratégies disponibles")
            return True
        except Exception as e:
            logger.error(f"❌ Erreur lors du rechargement de la configuration: {e}")
            return False
    
    async def execute_extended_strategy(self, profile_id: str, challenge_id: str,
                                      challenge_url: str, strategy_name: str) -> str:
        """Execute an extended strategy with timing - separates NOW vs FUTURE actions"""

        if strategy_name not in self.strategies_config:
            logger.info(f"🔄 Strategy '{strategy_name}' not in cache — reloading strategies.ini")
            self.reload_config()
        if strategy_name not in self.strategies_config:
            raise ValueError(f"Strategy '{strategy_name}' not found in strategies.ini")

        # Get user token
        user = config_manager.get_user(profile_id)
        if not user or not user.get('xtoken'):
            raise ValueError(f"No valid user token for profile {profile_id}")

        # Create API client
        api_client = GuruShotsAPI(user['xtoken'])

        # Get challenge end time from get_challenges() instead of get_challenge_details()
        challenge_end_time = await self._get_challenge_end_time(api_client, challenge_id)

        if challenge_end_time <= datetime.now():
            raise ValueError("Challenge has already ended")

        # Check if strategy has conditional scheduling
        schedule_when = self.strategies_config[strategy_name].get('schedule_when')
        if schedule_when:
            logger.info(f"⏰ Strategy '{strategy_name}' has conditional scheduling: {schedule_when}")
            return await self._schedule_conditional_strategy(
                profile_id, challenge_id, challenge_url, strategy_name,
                schedule_when, challenge_end_time
            )
        
        # Parse strategy actions
        actions = self._parse_strategy_actions(strategy_name, challenge_end_time)
        
        # Separate NOW actions from FUTURE actions
        now_actions = [a for a in actions if a.get('timing') == 'now']
        future_actions = [a for a in actions if a.get('timing') != 'now']
        
        # Execute NOW actions immediately
        now_results = []
        if now_actions:
            logger.info(f"⚡ Executing {len(now_actions)} immediate actions for strategy '{strategy_name}'")
            for action in now_actions:
                try:
                    result = await self._execute_single_action(api_client, challenge_id, challenge_url, action, profile_id)
                    now_results.append(result)
                    logger.info(f"✅ Immediate action {action['action']} completed: {result.get('success', False)}")
                except Exception as e:
                    logger.error(f"❌ Immediate action {action['action']} failed: {e}")
                    now_results.append({'success': False, 'error': str(e)})
        
        # Handle FUTURE actions if any - utiliser APScheduler
        execution_id = f"{strategy_name}_{challenge_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        if future_actions:
            self.active_executions[execution_id] = {
                'profile_id': profile_id,
                'challenge_id': challenge_id,
                'challenge_url': challenge_url,
                'strategy_name': strategy_name,
                'challenge_end_time': challenge_end_time,
                'actions': future_actions,
                'started_at': datetime.now(),
                'status': 'active',
                'api_client': api_client
            }
            
            # Programmer chaque action future via APScheduler
            await self._schedule_future_actions_with_apscheduler(execution_id, future_actions)
            logger.info(f"📅 Scheduled {len(future_actions)} future actions via APScheduler for strategy '{strategy_name}'")
        
        logger.info(f"🎯 Strategy '{strategy_name}' started: {len(now_actions)} immediate + {len(future_actions)} scheduled actions")
        
        # Créer la liste complète des actions pour la structure hiérarchique
        all_actions = now_actions + future_actions
        
        # Sauvegarder la stratégie avec la structure hiérarchique AVANT le cleanup
        await self._save_strategy_hierarchical(challenge_id, strategy_name, all_actions, profile_id, challenge_url)
        
        # Mettre à jour le status des actions immédiates qui viennent de s'exécuter
        for i, action in enumerate(now_actions):
            if i < len(now_results):
                result = now_results[i]
                if result.get('success', False):
                    await self._update_action_status_from_execution(challenge_id, action, 'completed', result.get('message', 'Action completed successfully'), profile_id)
                else:
                    await self._update_action_status_from_execution(challenge_id, action, 'failed', result.get('error', 'Action failed'), profile_id)
        
        # Si TOUTES les actions sont immédiates (pas d'actions futures), cleanup immédiatement
        # IMPORTANT: Cleanup même si certaines actions ont échoué, car elles ont été tentées
        if now_actions and not future_actions:
            logger.info(f"🧹 Toutes les actions sont immédiates, cleanup immédiat pour challenge {challenge_id}")
            await self._cleanup_completed_strategy(challenge_id, profile_id)
        elif now_actions and future_actions:
            logger.info(f"📝 Actions mixtes: {len(now_actions)} immédiates + {len(future_actions)} futures - cleanup après actions futures")
        elif not now_actions and future_actions:
            logger.info(f"📅 Seulement actions futures: {len(future_actions)} - cleanup après exécution")
        else:
            logger.info(f"⚠️  Aucune action valide trouvée pour '{strategy_name}' - cleanup immédiat")
            await self._cleanup_completed_strategy(challenge_id, profile_id)
        
        return execution_id
    
    async def _execute_single_action(self, api_client: GuruShotsAPI, challenge_id: str, challenge_url: str, action: Dict, profile_id: str) -> Dict[str, Any]:
        """Execute a single action immediately"""
        action_type = action['action']
        params = action['parameters']
        
        logger.info(f"⚡ Executing immediate {action_type} with params {params}")
        
        try:
            result = None
            if action_type == 'vote':
                result = await self._execute_vote_action(api_client, challenge_url, params, profile_id, str(challenge_id))
            
            elif action_type == 'submit':
                result = await self._execute_submit_action(api_client, int(challenge_id), params)
            
            elif action_type == 'swap':
                result = await self._execute_swap_action(api_client, int(challenge_id), params)
            
            elif action_type == 'boost':
                result = await self._execute_boost_action(api_client, int(challenge_id), challenge_url, params)
            
            elif action_type == 'turbo':
                result = await self._execute_turbo_action(api_client, int(challenge_id), challenge_url, params)

            elif action_type == 'unlocked_boost':
                result = await self._execute_unlocked_boost_action(api_client, int(challenge_id), challenge_url, params, profile_id)

            elif action_type == 'revote':
                result = await self._execute_revote_action(api_client, int(challenge_id), challenge_url, params, profile_id)

            elif action_type == 'cancel':
                # Annule simplement la stratégie en cours — le cleanup est déjà géré par cleanup_existing_strategy_for_challenge
                log_and_broadcast(f"🛑 Stratégie annulée pour challenge {challenge_id}", "info", profile_id)
                result = {'success': True, 'message': 'Strategy cancelled'}

            else:
                result = {'success': False, 'error': f'Unknown action: {action_type}'}

            # Déclencher un refresh du frontend pour les actions réussies
            if result and result.get('success', True):  # True par défaut si pas de champ success
                await connection_manager.notify_challenge_update(profile_id, {
                    "action": f"{action_type}_completed",
                    "challenge_id": challenge_id,
                    "strategy_type": "extended",
                    "immediate": True
                })
                logger.info(f"📡 Frontend refresh déclenché pour action {action_type} sur challenge {challenge_id}")
            
            return result
                
        except Exception as e:
            logger.error(f"Error executing {action_type}: {e}")
            return {'success': False, 'error': str(e)}
    
    def _is_timing_format(self, text: str) -> bool:
        """Check if text looks like a timing format"""
        timing_patterns = [
            r'now',
            r'end-\d+h\d+m\d+s',   # end-1h30m0s
            r'end-\d+m\d+s',        # end-4m0s
            r'next-\d+h\d+m\d+s',  # next-1h30m0s
            r'next-\d+m\d+s',       # next-4m0s
            r'at-\d{1,2}:\d{2}',    # at-14:30
        ]
        
        for pattern in timing_patterns:
            if re.match(pattern, text, re.IGNORECASE):
                return True
        return False
    
    def _parse_strategy_actions(self, strategy_name: str, challenge_end_time: datetime) -> List[Dict]:
        """Parse strategy actions from strategies.ini - supports both formats"""
        actions = []
        strategy_config = self.strategies_config[strategy_name]
        
        for step, action_string in strategy_config.items():
            if step == 'description':
                continue
            
            # Parse: "action, timing, param1, param2, ..." OR "timing, param1, param2, ..." (vote implicite)
            parts = [p.strip() for p in action_string.split(',')]
            
            if len(parts) < 1:
                logger.warning(f"Invalid action format: {action_string}")
                continue
            
            # Detect format: if first part looks like timing, assume vote action
            first_part = parts[0]
            if first_part.lower() == 'cancel':
                # Commande cancel sans timing ni paramètres → exécution immédiate
                action = 'cancel'
                timing = 'now'
                parameters = []
            elif self._is_timing_format(first_part):
                # Format: "timing, param1, param2, ..." - vote implicite
                action = 'vote'
                timing = first_part
                parameters = parts[1:] if len(parts) > 1 else []
            else:
                # Format: "action, timing, param1, param2, ..."
                if len(parts) < 2:
                    logger.warning(f"Invalid action format (missing timing): {action_string}")
                    continue
                action = first_part
                timing = parts[1]
                parameters = parts[2:] if len(parts) > 2 else []
            
            # Calculate scheduled time
            scheduled_time = self._calculate_scheduled_time(timing, challenge_end_time)
            
            if scheduled_time:
                actions.append({
                    'step': int(step),
                    'action': action,
                    'timing': timing,  # Original timing string for NOW detection
                    'parameters': parameters,
                    'scheduled_time': scheduled_time,
                    'executed': False,
                    'result': None
                })
        # Sort by scheduled time
        actions.sort(key=lambda a: a['scheduled_time'])
        return actions
    
    def _calculate_scheduled_time(self, timing: str, challenge_end_time: datetime) -> Optional[datetime]:
        """Calculate when to execute based on timing specification"""
        if timing.lower() == 'now':
            return datetime.now()

        # Parse at-HH:MM format (absolute time today, tomorrow if already past)
        at_match = re.match(r'^at-(\d{1,2}):(\d{2})$', timing)
        if at_match:
            h, m = int(at_match.group(1)), int(at_match.group(2))
            now = datetime.now()
            t = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if t <= now:
                t += timedelta(days=1)
            return t

        # Parse end-XhYmZs format before end-XmYs (more specific first)
        end_hour_match = re.match(r'^end-(\d+)h(\d+)m(\d+)s$', timing)
        if end_hour_match:
            h, m, s = int(end_hour_match.group(1)), int(end_hour_match.group(2)), int(end_hour_match.group(3))
            return challenge_end_time - timedelta(hours=h, minutes=m, seconds=s)

        # Parse end-XmYs format (e.g., end-3m30s, end-0m15s)
        end_match = re.match(r'^end-(\d+)m(\d+)s$', timing)
        if end_match:
            m, s = int(end_match.group(1)), int(end_match.group(2))
            return challenge_end_time - timedelta(minutes=m, seconds=s)

        # Parse next-XhYmZs format (e.g., next-1h30m0s) - delay from now
        next_hour_match = re.match(r'^next-(\d+)h(\d+)m(\d+)s$', timing)
        if next_hour_match:
            h, m, s = int(next_hour_match.group(1)), int(next_hour_match.group(2)), int(next_hour_match.group(3))
            return datetime.now() + timedelta(hours=h, minutes=m, seconds=s)

        # Parse next-XmYs format (e.g., next-4m0s) - delay from now
        next_match = re.match(r'^next-(\d+)m(\d+)s$', timing)
        if next_match:
            m, s = int(next_match.group(1)), int(next_match.group(2))
            return datetime.now() + timedelta(minutes=m, seconds=s)

        logger.warning(f"Could not parse timing: {timing}")
        return None
    
    async def _schedule_future_actions_with_apscheduler(self, execution_id: str, future_actions: List[Dict]):
        """Programme les actions futures via APScheduler au lieu d'asyncio"""
        try:
            # Importer APScheduler
            from app.services.strategy_scheduler import strategy_scheduler
            
            if not strategy_scheduler._running:
                logger.error("❌ APScheduler not running, cannot schedule future actions")
                return
            
            # Programmer chaque action individuellement avec profile_id
            context = self.active_executions[execution_id]
            profile_id = context['profile_id']
            challenge_id = context['challenge_id']
            challenge_url = context['challenge_url']

            for i, action in enumerate(future_actions):
                job_id = f"{profile_id}_extended_{execution_id}_action_{i}_{action['action']}"

                if action['action'] == 'revote':
                    # Le revote utilise le chemin isolé (_execute_action_wrapper) qui ne
                    # dépend pas du contexte d'exécution (lequel est nettoyé quand la
                    # stratégie se termine, avant que le revote ne s'exécute).
                    strategy_scheduler.scheduler.add_job(
                        func=self._execute_action_wrapper,
                        trigger='date',
                        run_date=action['scheduled_time'],
                        args=[str(challenge_id), 'revote', action['parameters'], profile_id, challenge_url],
                        id=job_id,
                        name=f"Extended revote for {execution_id} (profile: {profile_id})",
                        replace_existing=True,
                        coalesce=True,
                        max_instances=1,
                        misfire_grace_time=300
                    )
                else:
                    # Ajouter le job à APScheduler avec optimisations précision
                    strategy_scheduler.scheduler.add_job(
                        func=self._execute_scheduled_action,
                        trigger='date',
                        run_date=action['scheduled_time'],
                        args=[execution_id, i],
                        id=job_id,
                        name=f"Extended {action['action']} for {execution_id} (profile: {profile_id})",
                        replace_existing=True,
                        coalesce=True,
                        max_instances=1,
                        misfire_grace_time=3
                    )

                logger.info(f"📅 Scheduled action {action['action']} at {action['scheduled_time']} (job: {job_id})")
            
            logger.info(f"✅ All {len(future_actions)} actions scheduled via APScheduler")
            
        except Exception as e:
            logger.error(f"❌ Error scheduling actions via APScheduler: {e}")
            # Fallback sur l'ancienne méthode
            asyncio.create_task(self._execute_strategy_loop_fallback(execution_id))
    
    async def _execute_scheduled_action(self, execution_id: str, action_index: int):
        """Exécute une action programmée via APScheduler avec monitoring de précision"""
        execution_start_time = datetime.now()
        
        try:
            if execution_id not in self.active_executions:
                logger.warning(f"⚠️ Execution {execution_id} not found for scheduled action {action_index}")
                return
            
            context = self.active_executions[execution_id]
            if context['status'] != 'active':
                logger.info(f"⏹️ Execution {execution_id} no longer active, skipping action {action_index}")
                return
            
            actions = context['actions']
            if action_index >= len(actions):
                logger.error(f"❌ Action index {action_index} out of range for {execution_id}")
                return
            
            action = actions[action_index]
            
            # Vérifier la précision d'exécution
            expected_time = action.get('scheduled_time')
            if expected_time:
                delay = (execution_start_time - expected_time).total_seconds()
                if abs(delay) > 2:  # Plus de 2 secondes d'écart
                    logger.warning(f"⚠️ APScheduler precision issue: {delay:.2f}s delay for {action['action']} (expected: {expected_time.strftime('%H:%M:%S')}, actual: {execution_start_time.strftime('%H:%M:%S')})")
                else:
                    logger.info(f"✅ APScheduler precision OK: {delay:.2f}s delay for {action['action']}")
            
            # Marquer comme étant en cours d'exécution
            action['executing'] = True
            action['actual_execution_time'] = execution_start_time.isoformat()
            
            logger.info(f"🚀 Executing scheduled action {action['action']} for {execution_id} at {execution_start_time.strftime('%H:%M:%S.%f')}")
            
            # Exécuter l'action
            result = await self._execute_action(execution_id, action)
            action['result'] = result
            action['executing'] = False
            action['execution_duration'] = (datetime.now() - execution_start_time).total_seconds()

            # Revote se re-programme lui-même → pas encore "terminé" tant que completed != True
            if action['action'] == 'revote' and not result.get('completed', True):
                action['executed'] = False  # toujours en cours, ne pas déclencher completion
                logger.info(f"🔄 Revote rescheduled for {execution_id}, keeping action pending")
            else:
                action['executed'] = True

            logger.info(f"✅ Action {action['action']} completed in {action['execution_duration']:.2f}s")
            
            # Notifier la completion
            await self._notify_action_result(execution_id, action, result)
            
            # Vérifier si toutes les actions sont terminées
            await self._check_strategy_completion(execution_id)
            
        except Exception as e:
            logger.error(f"❌ Error executing scheduled action {action_index} for {execution_id}: {e}")
            # Marquer l'action comme échouée
            if execution_id in self.active_executions:
                context = self.active_executions[execution_id]
                if action_index < len(context['actions']):
                    context['actions'][action_index]['result'] = {'success': False, 'error': str(e)}
                    context['actions'][action_index]['executed'] = True
                    context['actions'][action_index]['executing'] = False
    
    async def _check_strategy_completion(self, execution_id: str):
        """Vérifie si toutes les actions d'une stratégie sont terminées.

        Les actions 'revote' sont indépendantes et gèrent leur propre cycle de vie.
        Elles n'entrent pas dans le calcul de complétion de la stratégie.
        """
        try:
            if execution_id not in self.active_executions:
                return

            context = self.active_executions[execution_id]
            actions = context['actions']

            # Exclure revote du check : il est autonome et se re-programme seul
            non_revote = [a for a in actions if a.get('action') != 'revote']

            # Si toutes les actions non-revote sont exécutées → stratégie terminée
            all_executed = all(action.get('executed', False) for action in non_revote) if non_revote else True

            if all_executed:
                # Marquer la stratégie comme terminée
                context['status'] = 'completed'
                logger.info(f"✅ Strategy {execution_id} completed - all actions executed")
                
                # Cleanup de la stratégie
                await self._cleanup_completed_strategy(context['challenge_id'], context['profile_id'])
                
                # Programmer la suppression de l'exécution après 5 minutes
                from app.services.strategy_scheduler import strategy_scheduler
                cleanup_job_id = f"{context['profile_id']}_cleanup_{execution_id}"
                strategy_scheduler.scheduler.add_job(
                    func=self._cleanup_execution_context,
                    trigger='date',
                    run_date=datetime.now() + timedelta(minutes=5),
                    args=[execution_id],
                    id=cleanup_job_id,
                    name=f"Cleanup {execution_id} (profile: {context['profile_id']})",
                    replace_existing=True,
                    coalesce=True,
                    max_instances=1,
                    misfire_grace_time=30  # Cleanup moins critique
                )
                logger.info(f"📅 Scheduled cleanup for {execution_id} in 5 minutes")
            
        except Exception as e:
            logger.error(f"❌ Error checking strategy completion: {e}")
    
    def _cleanup_execution_context(self, execution_id: str):
        """Nettoie le contexte d'exécution (appelé par APScheduler)"""
        try:
            if execution_id in self.active_executions:
                del self.active_executions[execution_id]
                logger.info(f"🧹 Cleaned up execution context for {execution_id}")
        except Exception as e:
            logger.error(f"❌ Error cleaning up execution context {execution_id}: {e}")
    
    async def _execute_strategy_loop_fallback(self, execution_id: str):
        """Fallback execution loop si APScheduler échoue"""
        context = self.active_executions[execution_id]
        actions = context['actions']
        
        logger.info(f"🔄 Strategy execution started (fallback) for {execution_id}")
        
        try:
            for action in actions:
                if context['status'] != 'active':
                    break
                
                # Wait until scheduled time
                now = datetime.now()
                if action['scheduled_time'] > now:
                    wait_seconds = (action['scheduled_time'] - now).total_seconds()
                    logger.info(f"⏰ Waiting {wait_seconds:.0f}s for {action['action']} action")
                    await asyncio.sleep(wait_seconds)
                
                # Check if still active
                if context['status'] != 'active':
                    break
                
                # Execute action
                try:
                    result = await self._execute_action(execution_id, action)
                    action['executed'] = True
                    action['result'] = result
                    
                    # Notify action completion
                    await self._notify_action_result(execution_id, action, result)
                    
                except Exception as e:
                    logger.error(f"Error executing {action['action']}: {str(e)}")
                    action['result'] = {'success': False, 'error': str(e)}
            
            # Mark as completed
            context['status'] = 'completed'
            logger.info(f"✅ Strategy {execution_id} completed (fallback)")
            
            # Cleanup de la stratégie dans gsgui.ini après exécution complète
            await self._cleanup_completed_strategy(context['challenge_id'], context['profile_id'])
            
        except Exception as e:
            logger.error(f"Strategy execution failed (fallback): {str(e)}")
            context['status'] = 'failed'
        
        finally:
            # Cleanup after delay
            await asyncio.sleep(300)  # Keep for 5 minutes
            if execution_id in self.active_executions:
                del self.active_executions[execution_id]
    
    def _has_pending_revote_job(self, challenge_id: str, profile_id: str) -> bool:
        """True si un job revote est encore programmé pour ce challenge/profil."""
        try:
            from app.services.strategy_scheduler import strategy_scheduler
            prefix = f"{profile_id}_extended_revote_{challenge_id}_"
            return any(job.id.startswith(prefix) for job in strategy_scheduler.scheduler.get_jobs())
        except Exception:
            return False

    def _has_other_pending_jobs(self, challenge_id: str, profile_id: str) -> bool:
        """True s'il reste des actions programmées (hors revote) pour ce challenge/profil."""
        try:
            from app.services.strategy_scheduler import strategy_scheduler
            revote_prefix = f"{profile_id}_extended_revote_{challenge_id}_"
            for job in strategy_scheduler.scheduler.get_jobs():
                if (job.id.startswith(f"{profile_id}_") and f"_{challenge_id}_" in job.id
                        and not job.id.startswith(revote_prefix)
                        and '_cleanup_' not in job.id):
                    return True
            return False
        except Exception:
            return True  # dans le doute, ne pas nettoyer

    async def _cleanup_completed_strategy(self, challenge_id: str, profile_id: str):
        """Nettoie une stratégie terminée de gsgui.ini"""
        try:
            logger.info(f"🧹 Cleanup de la stratégie terminée pour challenge {challenge_id} (profil: {profile_id})")
            
            # Importer la fonction de cleanup depuis gs_backend
            import sys
            import os
            # Ajouter le répertoire parent au path pour importer gs_backend
            backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
            if backend_dir not in sys.path:
                sys.path.insert(0, backend_dir)
            
            # Importer la fonction de suppression
            from gs_backend import remove_challenge_strategy, log_and_broadcast
            
            # Pour les stratégies auto-reprogrammables comme unlocked_boost,
            # ne pas supprimer du .ini car elles vont continuer en boucle
            is_auto_recurring = False
            for exec_id, ctx in self.active_executions.items():
                if str(ctx.get('challenge_id')) == str(challenge_id) and ctx.get('profile_id') == profile_id:
                    sname = ctx.get('strategy_name', '')
                    is_auto_recurring = sname == 'unlocked_boost' or any(
                        action.get('action') == 'revote'
                        and not action.get('result', {}).get('completed', False)
                        for action in ctx.get('actions', [])
                    )
                    break

            # Un revote qui se re-programme (job APScheduler en attente) garde la stratégie active,
            # même quand il n'y a pas de contexte d'exécution (stratégie 100 % immédiate, ex. Stratégie+)
            if not is_auto_recurring and self._has_pending_revote_job(challenge_id, profile_id):
                is_auto_recurring = True

            success = True
            if not is_auto_recurring:
                # Supprimer la stratégie du fichier gsgui.ini (sauf si auto-récurrente)
                success = remove_challenge_strategy(challenge_id, profile_id)
            
            if success:
                if is_auto_recurring:
                    cleanup_message = f"🔄 Stratégie récurrente continuée pour challenge {challenge_id}"
                else:
                    cleanup_message = f"🧹 Stratégie extended terminée et nettoyée pour challenge {challenge_id}"
                logger.info(cleanup_message)
                log_and_broadcast(cleanup_message, "cleanup", profile_id)
                
                # Déclencher un refresh du frontend via WebSocket
                await connection_manager.notify_challenge_update(profile_id, {
                    "action": "strategy_cleanup_completed",
                    "challenge_id": challenge_id,
                    "strategy_type": "extended"
                })
                logger.info(f"📡 Frontend refresh déclenché pour challenge {challenge_id}")
            else:
                logger.warning(f"⚠️ Stratégie déjà nettoyée pour challenge {challenge_id}")
                
        except Exception as e:
            logger.error(f"❌ Erreur cleanup stratégie extended: {e}")
    
    async def _execute_action(self, execution_id: str, action: Dict) -> Dict[str, Any]:
        """Execute a single action"""
        context = self.active_executions[execution_id]
        api_client = context['api_client']
        challenge_id = int(context['challenge_id'])
        challenge_url = context['challenge_url']
        profile_id = context['profile_id']
        
        action_type = action['action']
        params = action['parameters']
        
        logger.info(f"🔧 Executing {action_type} with params {params}")
        
        # Get challenge title for better logging
        profile_id = context['profile_id']
        challenge_title = get_challenge_title_from_cache(str(challenge_id))
        challenge_name = challenge_title if challenge_title != str(challenge_id) else f"Challenge {challenge_id}"
        
        # Log action start to frontend
        log_and_broadcast(
            f"🔧 Executing {action_type} action on {challenge_name}...",
            level="info",
            profile_id=profile_id,
            challenge_id=str(challenge_id)
        )
        
        try:
            result = None
            if action_type == 'vote':
                result = await self._execute_vote_action(api_client, challenge_url, params, profile_id, str(challenge_id))
            
            elif action_type == 'submit':
                result = await self._execute_submit_action(api_client, challenge_id, params)
            
            elif action_type == 'swap':
                result = await self._execute_swap_action(api_client, challenge_id, params)
            
            elif action_type == 'boost':
                result = await self._execute_boost_action(api_client, challenge_id, challenge_url, params)
            
            elif action_type == 'turbo':
                result = await self._execute_turbo_action(api_client, challenge_id, challenge_url, params)

            elif action_type == 'unlocked_boost':
                result = await self._execute_unlocked_boost_action(api_client, challenge_id, challenge_url, params, profile_id)

            elif action_type == 'revote':
                result = await self._execute_revote_action(api_client, challenge_id, challenge_url, params, profile_id)

            else:
                result = {'success': False, 'error': f'Unknown action: {action_type}'}

            # Déclencher un refresh du frontend pour les actions futures réussies
            profile_id = context['profile_id']
            if result and result.get('success', True):  # True par défaut si pas de champ success
                await connection_manager.notify_challenge_update(profile_id, {
                    "action": f"{action_type}_completed",
                    "challenge_id": str(challenge_id),
                    "strategy_type": "extended",
                    "immediate": False
                })
                logger.info(f"📡 Frontend refresh déclenché pour action future {action_type} sur challenge {challenge_id}")
            
            return result
                
        except Exception as e:
            return {'success': False, 'error': str(e)}
    
    async def _execute_vote_action(self, api_client: GuruShotsAPI, challenge_url: str, params: List[str], profile_id: str = None, challenge_id: str = None) -> Dict:
        """Execute vote action using the same approach as simple_vote()"""
        if not params:
            return {'success': False, 'error': 'Vote count required'}
        try:
            if int(params[0]) <= 0:
                logger.info(f"⏭️ Vote count 0 skipped for challenge {challenge_id}")
                return {'success': True, 'message': 'Skipped (vote count 0)', 'vote_count': 0}
        except (ValueError, IndexError):
            pass
        
        try:
            vote_count = int(params[0])
            
            # Si pas d'URL fournie, on ne peut pas voter
            if not challenge_url:
                return {
                    'success': False, 
                    'error': 'Challenge URL is required for voting',
                    'vote_count': vote_count,
                    'challenge_url': challenge_url
                }
            
            # Utiliser le challenge_id passé en paramètre
            if challenge_id:
                challenge_name = get_challenge_title_from_cache(str(challenge_id))
            else:
                challenge_name = "Unknown Challenge"
            
            # Log avant l'action avec WebSocket
            log_and_broadcast(f"🗳️ Executing vote: {vote_count} votes on {challenge_name}", "info", profile_id)
            logger.info(f"🗳️ Executing vote: {vote_count} votes on {challenge_url}")
            
            # Utiliser exactement la même méthode que simple_vote() qui fonctionne
            vote_result = await api_client.execute_simple_vote(challenge_url, vote_count)
            
            # Convert VoteResult dataclass to dictionary format (FIX pour éviter l'erreur .get())
            if hasattr(vote_result, 'success'):
                result = {
                    'success': vote_result.success,
                    'message': getattr(vote_result, 'message', ''),
                    'vote_count': vote_count,
                    'challenge_url': challenge_url,
                    'result_data': getattr(vote_result, 'result_data', None)
                }
            else:
                # Si c'est déjà un dictionnaire, utiliser tel quel
                result = vote_result
                result.update({
                    'vote_count': vote_count,
                    'challenge_url': challenge_url
                })
            
            # Log du résultat avec WebSocket
            if result['success']:
                log_and_broadcast(f"✅ Vote successful: {vote_count} votes cast on {challenge_name} - {result['message']}", "success", profile_id)
                logger.info(f"✅ Vote successful: {vote_count} votes cast - {result['message']}")
            else:
                log_and_broadcast(f"❌ Vote failed on {challenge_name}: {result['message']}", "error", profile_id)
                logger.error(f"❌ Vote failed: {result['message']}")
                
            return result
            
        except ValueError:
            return {'success': False, 'error': 'Invalid vote count'}
        except Exception as e:
            logger.error(f"❌ Vote execution error: {str(e)}")
            return {
                'success': False, 
                'error': f'Vote execution error: {str(e)}',
                'vote_count': vote_count if 'vote_count' in locals() else 0,
                'challenge_url': challenge_url
            }
    
    async def _execute_submit_action(self, api_client: GuruShotsAPI, challenge_id: int, params: List[str]) -> Dict:
        """Execute submit action - submit multiple photos with IDs passed as hard parameters"""
        try:
            if not params:
                return {'success': True, 'message': 'no Image ID(s) for submit'}
            
            # All parameters are photo IDs to submit (no index resolution needed)
            image_ids = [param.strip() for param in params if param.strip()]
            
            if not image_ids:
                return {'success': False, 'error': 'No valid image IDs provided'}
            
            logger.info(f"📸 Submitting {len(image_ids)} photos to challenge {challenge_id}: {image_ids}")
            
            # Use submit_photo method with ALL IDs at once (creates image_ids[0], image_ids[1], etc.)
            result = await api_client.submit_photo(challenge_id, image_ids)

            if result.get('success', True):  # Assume success if not explicitly failed
                # Log IMPORTANT - Action de submit exécutée
                strategy_logger.info(f"📸 SUBMIT executed: {len(image_ids)} photos to challenge {challenge_id}")
                return {
                    'success': True,
                    'message': f'Submitted {len(image_ids)} photos to challenge {challenge_id}',
                    'challenge_id': challenge_id,
                    'image_ids': image_ids,
                    'submission_count': len(image_ids)
                }
            else:
                error_msg = result.get('error', 'Submission failed')
                logger.error(f"❌ Submit failed: {error_msg}")
                return {'success': False, 'error': error_msg}
                
        except Exception as e:
            logger.error(f"❌ Exception during submit: {str(e)}")
            return {'success': False, 'error': str(e)}
    
    async def _execute_swap_action(self, api_client: GuruShotsAPI, challenge_id: int, params: List[str]) -> Dict:
        """Execute swap action"""
        if len(params) < 2:
            return {'success': False, 'error': 'Two image IDs required for swap'}

        current_photo_id, new_photo_id = params[0], params[1]
        result = await api_client.swap_photo(challenge_id, current_photo_id, new_photo_id)

        if result.get('success', True):
            # Log IMPORTANT - Action de swap exécutée
            strategy_logger.info(f"🔄 SWAP executed: {current_photo_id} → {new_photo_id} in challenge {challenge_id}")

        return result
    
    async def _execute_boost_action(self, api_client: GuruShotsAPI, challenge_id: int, 
                              challenge_url: str, params: List[str]) -> Dict:
        """Execute boost action - same logic as turbo with FRESH photo list and index resolution"""
        try:
            logger.info(f"🚀 Starting boost action for challenge {challenge_id}")
            
            if not params:
                target_photo_id = await self._get_current_user_photo_first_available_index(api_client, challenge_id)


            else: # Check if a photo index is specified for targeting
                target_photo_id = None
                param = params[0].strip()

                # Handle index notation
                if param.startswith('[') and param.endswith(']'):
                    index_str = param[1:-1]
                else:
                    index_str = param
                    if index_str.isdigit():
                        index_str = int(index_str) - 1

                if index_str.isdigit():
                    logger.info(f"🎯 Resolving photo index [{index_str}] by fetching FRESH challenge data for boost")

                    # GET FRESH CHALLENGE DATA at execution time (same as turbo)
                    target_photo_id = await self._get_current_user_photo_by_index(api_client, challenge_id, index_str)
                    if target_photo_id:
                        logger.info(f"✅ Boost will target photo {target_photo_id} (index [{index_str}] from fresh data)")
                    else:
                        logger.error(f"❌ Could not resolve photo index [{index_str}] from current challenge data")
                        return {'success': False, 'error': f'Could not resolve photo index {index_str}'}
                else:
                    target_photo_id = param
                    logger.info(f"🎯 Boost will target specific photo: {target_photo_id}")
            
            if not target_photo_id:
                logger.error("❌ No target photo specified for boost action")
                return {'success': False, 'error': 'No target photo specified'}
            
            # Use boost_photo method
            logger.info(f"⚡ Calling boost_photo(challenge_id={challenge_id}, photo_id={target_photo_id})")
            result = await api_client.boost_photo(challenge_id, target_photo_id)
            
            if result.get('success', True):
                logger.info(f"⚡ Successfully boosted photo {target_photo_id} in challenge {challenge_id}")
                return {
                    'success': True,
                    'message': f'Boosted photo {target_photo_id}',
                    'challenge_id': challenge_id,
                    'target_photo_id': target_photo_id,
                    'resolved_from_index': index_str if index_str.isdigit() else None
                }
            else:
                error_msg = result.get('error', 'Boost failed')
                logger.error(f"❌ Boost failed: {error_msg}")
                return {'success': False, 'error': error_msg}
                
        except Exception as e:
            logger.error(f"❌ Exception during boost: {str(e)}")
            return {'success': False, 'error': str(e)}
    
    async def _execute_turbo_action(self, api_client: GuruShotsAPI, challenge_id: int, challenge_url: str, params: List[str]) -> Dict:
        """Execute turbo action - fetch FRESH photo list at execution time for accurate targeting"""
        try:
            logger.info(f"🚀 Starting turbo action for challenge {challenge_id}")
            
            # Check if a photo index is specified for targeting
            target_photo_id = None
            if params and params[0].strip():
                param = params[0].strip()
                
                # Handle index notation
                if param.startswith('[') and param.endswith(']'):
                    index_str = param[1:-1]
                else:
                    index_str = param
                    if index_str.isdigit():
                        index_str = int(index_str) - 1
                
                if index_str.isdigit():
                    logger.info(f"🎯 Resolving photo index [{index_str}] by fetching FRESH challenge data")
                    
                    # GET FRESH CHALLENGE DATA at execution time
                    target_photo_id = await self._get_current_user_photo_by_index(api_client, challenge_id, index_str)
                    if target_photo_id:
                        logger.info(f"✅ Turbo will target photo {target_photo_id} (index [{index_str}] from fresh data)")
                    else:
                        logger.error(f"❌ Could not resolve photo index [{index_str}] from current challenge data")
                        return {'success': False, 'error': f'Could not resolve photo index {index_str}'}
                else:
                    target_photo_id = param
                    logger.info(f"🎯 Turbo will target specific photo: {target_photo_id}")
            else:
                target_photo_id = await self._get_current_user_photo_first_available_index(api_client, challenge_id)

            if not target_photo_id:
                logger.error("❌ No target photo specified for turbo action")
                return {'success': False, 'error': 'No target photo specified'}
            
            # Use set_turbo method (unlock turbo)
            result = await api_client.set_turbo(challenge_id, target_photo_id)

            if result.get('success', True):
                # Log IMPORTANT - Action de turbo exécutée
                strategy_logger.info(f"🚀 TURBO executed: unlocked for challenge {challenge_id}, photo {target_photo_id}")
                return {
                    'success': True,
                    'message': f'Unlocked turbo for challenge {challenge_id}',
                    'challenge_id': challenge_id,
                    'target_photo_id': target_photo_id,
                    'note': 'Turbo unlocked - specific photo targeting may require additional implementation'
                }
            else:
                error_msg = result.get('error', 'Turbo unlock failed')
                logger.error(f"❌ Turbo unlock failed: {error_msg}")
                return {'success': False, 'error': error_msg}
                
        except Exception as e:
            logger.error(f"❌ Exception during turbo unlock: {str(e)}")
            return {'success': False, 'error': str(e)}

    async def _execute_unlocked_boost_action(self, api_client: GuruShotsAPI, challenge_id: int, challenge_url: str,
                                    params: List[str], profile_id: str) -> Dict:
        """Execute unlocked action - fetch FRESH photo list at execution time for accurate targeting"""
        try:
            logger.info(f"🚀 Starting unlocked action for challenge {challenge_id}")

            # Check if a photo index is specified for targeting
            target_photo_id = None
            if params and params[0].strip():
                param = params[0].strip()

                # Handle index notation
                if param.startswith('[') and param.endswith(']'):
                    index_str = param[1:-1]
                else:
                    index_str = param

                if index_str.isdigit():
                    index = int(index_str)
                    logger.info(f"🎯 Resolving photo index [{index}] by fetching FRESH challenge data")

                    # GET FRESH CHALLENGE DATA at execution time
                    target_photo_id = await self._get_current_user_photo_by_index(api_client, challenge_id, index)
                    if target_photo_id:
                        logger.info(f"✅ Turbo will target photo {target_photo_id} (index [{index}] from fresh data)")
                    else:
                        logger.error(f"❌ Could not resolve photo index [{index}] from current challenge data")
                        return {'success': False, 'error': f'Could not resolve photo index {index}'}
                else:
                    target_photo_id = param
                    logger.info(f"🎯 Turbo will target specific photo: {target_photo_id}")

            if not target_photo_id:
                logger.error("❌ No target photo specified for turbo action")
                return {'success': False, 'error': 'No target photo specified'}

            # Use set_turbo method (unlock turbo)
            logger.info(f"🚀 Calling set_turbo(challenge_id={challenge_id}, photo_id={target_photo_id})")

            available = await self._get_challenge_boost_unlocked(api_client, challenge_id)

            if available == 'BOOST':
                result = await self._execute_boost_action(api_client, challenge_id, challenge_url,params)
                if result.get('success', True):
                    logger.info(f"🚀 Successfully unlocked turbo for challenge {challenge_id}")
                    vote_result = await api_client.execute_simple_vote(challenge_url, 100)
                    if vote_result.get('success', True):
                        return {
                            'success': True,
                            'message': f'Unlocked turbo for challenge {challenge_id} boosted and vote',
                            'challenge_id': challenge_id,
                            'target_photo_id': target_photo_id,
                            'note': 'Turbo unlocked - specific photo targeting may require additional implementation',
                            'completed': True
                        }
                    else:
                        error_msg = result.get('error', 'Turbo unlock failed')
                        logger.error(f"❌ Boost, votes failed: {error_msg}")
                        return {'success': False, 'error': error_msg, 'completed': True}
                else:
                    error_msg = result.get('error', 'Turbo unlock failed')
                    logger.error(f"❌ Turbo unlock failed: {error_msg}")
                    return {'success': False, 'error': error_msg, 'completed': True}

            if available == 'USED':
                # Le boost a déjà été utilisé - marquer la tâche comme terminée définitivement
                logger.info(f"🏁 Boost already used for challenge {challenge_id} - task completed successfully")
                return {
                    'success': True,
                    'message': f'Boost already used for challenge {challenge_id} - monitoring completed',
                    'challenge_id': challenge_id,
                    'completed': True
                }

            if available == 'LOCKED':
                # Vérifier si le challenge est encore actif et si tous les boosts ne sont pas déjà utilisés
                try:
                    logger.info(f"🔍 TEMP DEBUG: About to call get_challenges() for challenge {challenge_id}")
                    active_challenges = await api_client.get_challenges()
                    logger.info(f"🔍 TEMP DEBUG: get_challenges() returned {len(active_challenges) if active_challenges else 0} challenges")
                    
                    # Debug: afficher les IDs des challenges trouvés
                    challenge_ids = [str(c.id) for c in active_challenges]
                    logger.info(f"🔍 DEBUG: Searching for challenge {challenge_id} (type: {type(challenge_id)}) in {len(active_challenges)} challenges")
                    logger.info(f"🔍 DEBUG: Available challenge IDs: {challenge_ids[:10]}{'...' if len(challenge_ids) > 10 else ''}")
                    
                    # Comparaison robuste avec conversion en string
                    target_id = str(challenge_id)
                    challenge_still_active = any(str(c.id) == target_id for c in active_challenges)
                    
                    if not challenge_still_active:
                        logger.info(f"⏹️ Challenge {challenge_id} is no longer active - stopping unlocked_boost monitoring")
                        logger.info(f"🔍 DEBUG: Target ID '{target_id}' not found in available IDs: {challenge_ids}")
                        return {
                            'success': True,
                            'message': f'Challenge {challenge_id} ended - stopped unlocked_boost monitoring',
                            'challenge_id': challenge_id,
                            'stopped': True
                        }
                    
                    
                    logger.info(f"🔄 Challenge {challenge_id} still active, boost not yet unlocked - rescheduling in 10 minutes")
                    
                    # Programme directement le prochain job unlocked_boost au lieu de relancer toute une stratégie
                    from app.services.strategy_scheduler import strategy_scheduler
                    next_run_time = datetime.now() + timedelta(minutes=10)
                    job_id = f"{profile_id}_extended_unlocked_boost_{challenge_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_action_0_unlocked_boost"
                    
                    strategy_scheduler.scheduler.add_job(
                        func=self._execute_action_wrapper,
                        trigger='date',
                        run_date=next_run_time,
                        args=[challenge_id, 'unlocked_boost', params, profile_id, challenge_url],
                        id=job_id,
                        name=f"Extended unlocked_boost for unlocked_boost_{challenge_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')} (profile: {profile_id})",
                        replace_existing=True,  # Important: remplace l'ancien job
                        coalesce=True,
                        max_instances=1,
                        misfire_grace_time=300
                    )
                    
                    logger.info(f"⏰ Reprogrammed unlocked_boost for challenge {challenge_id} at {next_run_time}")
                    
                    return {
                        "success": True,
                        "job_id": job_id,
                        "next_run": next_run_time.isoformat(),
                        "message": f"Rescheduled unlocked_boost check in 10 minutes"
                    }
                except Exception as check_error:
                    logger.error(f"❌ Error checking if challenge {challenge_id} is active: {check_error}")
                    # En cas d'erreur, on arrête plutôt que de continuer en boucle
                    return {
                        'success': False,
                        'error': f'Could not verify if challenge {challenge_id} is still active: {check_error}',
                        'challenge_id': challenge_id,
                        'stopped': True
                    }

        except Exception as e:
            logger.error(f"❌ Exception during turbo unlock: {str(e)}")
            return {'success': False, 'error': str(e)}
    
    def _execute_action_wrapper(self, challenge_id: str, action_type: str, params: List[str], profile_id: str, challenge_url: str):
        """Wrapper pour exécuter une action isolée depuis APScheduler"""
        job_id = None
        try:
            # Récupérer le job_id depuis APScheduler (note: le timestamp exact peut différer)
            from app.services.strategy_scheduler import strategy_scheduler
            # Rechercher le job par pattern au lieu d'utiliser un timestamp exact
            current_job = None
            for job in strategy_scheduler.scheduler.get_jobs():
                if (f"{profile_id}_extended_unlocked_boost_{challenge_id}_" in job.id or
                        f"{profile_id}_extended_revote_{challenge_id}_" in job.id):
                    current_job = job
                    break
            if current_job:
                job_id = current_job.id
            
            # Cette fonction est appelée par APScheduler, donc on doit gérer l'async
            import asyncio
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            
            try:
                # Marquer le job comme en cours
                if job_id:
                    loop.run_until_complete(self._update_job_status(job_id, challenge_id, 'running', '', profile_id))
                
                result = loop.run_until_complete(self._execute_single_isolated_action(challenge_id, action_type, params, profile_id, challenge_url))
                
                # Mettre à jour le status selon le résultat
                if job_id:
                    if result and result.get('success', False):
                        message = result.get('message', 'Action completed successfully')
                        loop.run_until_complete(self._update_job_status(job_id, challenge_id, 'completed', message, profile_id))
                    else:
                        error_msg = result.get('error', 'Action failed')
                        loop.run_until_complete(self._update_job_status(job_id, challenge_id, 'failed', error_msg, profile_id))
                        
                logger.info(f"✅ Action wrapper completed for {action_type} on challenge {challenge_id}: {result}")
            finally:
                loop.close()
                
        except Exception as e:
            logger.error(f"❌ Error in action wrapper for {action_type} on challenge {challenge_id}: {e}")
            # Marquer le job comme échoué si possible
            if job_id:
                try:
                    import asyncio
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    try:
                        loop.run_until_complete(self._update_job_status(job_id, challenge_id, 'failed', str(e), profile_id))
                    finally:
                        loop.close()
                except:
                    pass
    
    async def _execute_single_isolated_action(self, challenge_id: str, action_type: str, params: List[str], profile_id: str, challenge_url: str):
        """Exécute une action isolée (pour reprogrammation unlocked_boost)"""
        try:
            logger.info(f"🔧 Executing {action_type} action on Challenge {challenge_id}...")
            
            # Get user token and create API client
            user = config_manager.get_user(profile_id)
            if not user or not user.get('xtoken'):
                logger.error(f"No valid user token for profile {profile_id}")
                return {'success': False, 'error': f'No valid user token for profile {profile_id}'}
            
            # Create API client
            from app.services.gurushots_api import GuruShotsAPI
            api_client = GuruShotsAPI(user['xtoken'])
            
            # Execute the specific action
            if action_type == 'unlocked_boost':
                result = await self._execute_unlocked_boost_action(api_client, int(challenge_id), challenge_url, params, profile_id)
            elif action_type == 'revote':
                result = await self._execute_revote_action(api_client, int(challenge_id), challenge_url, params, profile_id)
                if result.get('completed', False):
                    await self._cleanup_revote_strategy(str(challenge_id), profile_id)
                    # Revote terminé : si plus rien d'autre n'est programmé, la stratégie est finie
                    # → on la retire de gsgui.ini (le nom disparaît alors de la colonne Stratégie)
                    if not self._has_other_pending_jobs(str(challenge_id), profile_id):
                        await self._cleanup_completed_strategy(str(challenge_id), profile_id)
            else:
                logger.error(f"Unknown action type: {action_type}")
                return {'success': False, 'error': f'Unknown action type: {action_type}'}

            return result
            
        except Exception as e:
            logger.error(f"❌ Error executing isolated action {action_type}: {e}")
            return {'success': False, 'error': str(e)}

    async def _execute_revote_action(self, api_client, challenge_id: int, challenge_url: str,
                                     params: List[str], profile_id: str) -> Dict:
        """
        Vote N times when exposure drops below a threshold.
        Reschedules itself every 5 minutes until condition is met, challenge ends, or deadline passed.

        params: ["<50", "50"] or ["<50", "50", "end-1h0m0s"]
          - params[0]: condition, e.g. "<50" (exposure < 50%)
          - params[1]: vote count when condition is met
          - params[2]: optional deadline offset before challenge end (e.g. "end-1h0m0s")
        """
        try:
            if len(params) < 2:
                return {'success': False, 'error': 'revote requires: condition (e.g. <50) and vote_count'}

            condition_str = params[0].strip()
            vote_count = int(params[1].strip())
            deadline_str = params[2].strip() if len(params) > 2 else None

            # Parse condition operator and threshold
            condition_match = re.match(r'([<>]=?)(\d+)', condition_str)
            if not condition_match:
                return {'success': False, 'error': f'Invalid condition: {condition_str} (use e.g. <50, >=30)'}
            operator = condition_match.group(1)
            threshold = int(condition_match.group(2))

            # Fetch fresh challenge data
            active_challenges = await api_client.get_challenges()
            target = next((c for c in active_challenges if str(c.id) == str(challenge_id)), None)

            if target is None:
                logger.info(f"⏹️ Challenge {challenge_id} no longer active - stopping revote")
                return {'success': True, 'completed': True, 'stopped': True,
                        'message': f'Challenge {challenge_id} ended - revote stopped'}

            current_exposure = target.exposure
            challenge_end_time = target.end_time

            # Check deadline: stop rescheduling if we're within deadline_delta of the end
            if deadline_str:
                dl_match = (re.match(r'end-(\d+)h(\d+)m(\d+)s', deadline_str) or
                            re.match(r'end-(\d+)m(\d+)s', deadline_str))
                if dl_match:
                    groups = dl_match.groups()
                    if len(groups) == 3:
                        hours, minutes, seconds = int(groups[0]), int(groups[1]), int(groups[2])
                    else:
                        hours, minutes, seconds = 0, int(groups[0]), int(groups[1])
                    deadline_delta = timedelta(hours=hours, minutes=minutes, seconds=seconds)
                    time_remaining = challenge_end_time - datetime.now()
                    if time_remaining < deadline_delta:
                        logger.info(f"⏹️ Revote deadline reached for challenge {challenge_id} "
                                    f"(remaining={time_remaining}, limit={deadline_delta})")
                        return {'success': True, 'completed': True, 'stopped': True,
                                'message': f'Deadline reached - revote stopped ({time_remaining} remaining)'}

            # Evaluate condition
            ops = {'<': lambda a, b: a < b, '<=': lambda a, b: a <= b,
                   '>': lambda a, b: a > b, '>=': lambda a, b: a >= b}
            condition_met = ops.get(operator, lambda a, b: False)(current_exposure, threshold)

            logger.info(f"🔍 Revote check challenge {challenge_id}: "
                        f"exposure={current_exposure}%, condition={condition_str}, met={condition_met}")

            if condition_met:
                logger.info(f"✅ Revote condition met (exposure={current_exposure}% {condition_str}) "
                            f"- voting {vote_count} times")
                vote_result = await self._execute_vote_action(
                    api_client, challenge_url, [str(vote_count)], profile_id, str(challenge_id))
                return {
                    'success': vote_result.get('success', True),
                    'completed': True,
                    'message': (f'Revote executed: exposure was {current_exposure}% ({condition_str}), '
                                f'voted {vote_count} times'),
                    'exposure_at_vote': current_exposure,
                    'votes_cast': vote_count
                }
            else:
                # Intervalle adaptatif : plus fréquent quand on approche du seuil
                gap = current_exposure - threshold  # positif si encore au-dessus
                if gap <= 15:
                    check_interval = 1   # < seuil+15% → check toutes les minutes
                elif gap <= 30:
                    check_interval = 2   # < seuil+30% → check toutes les 2 minutes
                else:
                    check_interval = 5   # loin du seuil → check toutes les 5 minutes
                from app.services.strategy_scheduler import strategy_scheduler
                next_run_time = datetime.now() + timedelta(minutes=check_interval)
                job_id = (f"{profile_id}_extended_revote_{challenge_id}_"
                          f"{datetime.now().strftime('%Y%m%d_%H%M%S')}")
                strategy_scheduler.scheduler.add_job(
                    func=self._execute_action_wrapper,
                    trigger='date',
                    run_date=next_run_time,
                    args=[str(challenge_id), 'revote', params, profile_id, challenge_url],
                    id=job_id,
                    name=f"Revote check for challenge {challenge_id} (profile: {profile_id})",
                    replace_existing=True,
                    coalesce=True,
                    max_instances=1,
                    misfire_grace_time=300
                )
                logger.info(f"⏰ Revote rescheduled for challenge {challenge_id} at {next_run_time} "
                            f"(exposure={current_exposure}%, gap={gap}%, interval={check_interval}min, waiting for {condition_str})")
                return {
                    'success': True,
                    'completed': False,
                    'rescheduled': True,
                    'next_run': next_run_time.isoformat(),
                    'message': (f'Exposure {current_exposure}% does not meet {condition_str} '
                                f'- checking again at {next_run_time.strftime("%H:%M:%S")} '
                                f'(in {check_interval}min)')
                }

        except Exception as e:
            logger.error(f"❌ Error executing revote action on challenge {challenge_id}: {e}")
            return {'success': False, 'error': str(e)}

    async def _cleanup_revote_strategy(self, challenge_id: str, profile_id: str):
        """Arrête les jobs APScheduler revote sans toucher à la stratégie globale."""
        try:
            from app.services.strategy_scheduler import strategy_scheduler
            prefix = f"{profile_id}_extended_revote_{challenge_id}_"
            removed = []
            for job in strategy_scheduler.scheduler.get_jobs():
                if job.id.startswith(prefix):
                    job.remove()
                    removed.append(job.id)
            msg = f"⏹️ Revote arrêté pour challenge {challenge_id}"
            logger.info(msg + (f" (jobs supprimés: {removed})" if removed else ""))
            await connection_manager.notify_challenge_update(profile_id, {
                "action": "revote_completed",
                "challenge_id": challenge_id,
            })
        except Exception as e:
            logger.error(f"❌ Erreur cleanup revote pour challenge {challenge_id}: {e}")

    async def _resolve_photo_by_index(self, api_client: GuruShotsAPI, challenge_id: int, index: int) -> Optional[str]:
        """Resolve photo ID by index (0=most votes, 1=second most, etc.)"""
        try:
            # Get current user info to identify them in ranking
            current_user_info = await self._get_current_user_info(api_client)
            if not current_user_info:
                logger.error("Could not identify current user")
                return None
            
            current_username = current_user_info.get('username', '').lower()
            current_user_id = current_user_info.get('user_id')
            
            logger.info(f"Resolving photo index {index} for user {current_username}")
            
            # Get challenge ranking to find user's photos
            ranking = await api_client.get_challenge_followings(challenge_id, limit=500)
            
            if not ranking.get('items'):
                logger.error("No ranking data available")
                return None
            
            # Find current user in ranking
            user_data = None
            for participant in ranking['items']:
                member = participant.get('member', {})
                participant_username = member.get('user_name', '').lower()
                participant_user_id = member.get('id')
                
                # Match by username or user_id
                if ((current_username and participant_username == current_username) or 
                    (current_user_id and participant_user_id == current_user_id)):
                    user_data = participant
                    break
            
            if not user_data:
                logger.error(f"Current user not found in challenge {challenge_id} ranking")
                return None
            
            # Get user's photos/entries
            entries = user_data.get('entries', [])
            if not entries:
                logger.error("User has no photos in this challenge")
                return None
            
            # Sort entries by votes (descending: most votes first)
            sorted_entries = sorted(entries, key=lambda x: x.get('votes', 0), reverse=True)
            
            # Check if index is valid
            if index < 0 or index >= len(sorted_entries):
                logger.error(f"Photo index {index} out of range (user has {len(sorted_entries)} photos)")
                return None
            
            # Get photo ID at requested index
            selected_photo = sorted_entries[index]
            photo_id = selected_photo['id']
            photo_votes = selected_photo.get('votes', 0)
            
            logger.info(f"✅ Resolved index [{index}] -> photo {photo_id} with {photo_votes} votes")
            
            return photo_id
            
        except Exception as e:
            logger.error(f"Error resolving photo index {index}: {e}")
            return None

    async def _get_current_user_info(self, api_client: GuruShotsAPI) -> Optional[Dict[str, Any]]:
        """Get current user information to identify them in rankings"""
        try:
            # Method 1: Try to get user info directly from API
            try:
                user_info = await api_client.get_current_user_info()
                if user_info and user_info.get('user_id'):
                    return {
                        'username': user_info.get('username', ''),
                        'user_id': user_info.get('user_id'),
                        'name': user_info.get('name', '')
                    }
            except Exception as e:
                logger.debug(f"Direct user info method failed: {e}")
            
            # Method 2: Try to get user info from challenges page
            try:
                challenges_response = await api_client.get_challenges()
                
                # Look for user info in challenges response
                if challenges_response and 'user' in challenges_response:
                    user_info = challenges_response['user']
                    return {
                        'username': user_info.get('username', ''),
                        'user_id': user_info.get('id'),
                        'name': user_info.get('name', '')
                    }
                
                # Method 3: Try to get user profile via a challenge detail call
                challenges = challenges_response.get('challenges', [])
                if challenges:
                    # Take first challenge and get its details
                    first_challenge_url = challenges[0].get('url', '')
                    if first_challenge_url:
                        challenge_details = await api_client.get_challenge_details(first_challenge_url)
                        
                        # Look for current user info in challenge details
                        challenge_data = challenge_details.get('challenge', {})
                        member_data = challenge_data.get('member', {})
                        
                        if member_data:
                            return {
                                'username': member_data.get('user_name', ''),
                                'user_id': member_data.get('id'),
                                'name': member_data.get('name', '')
                            }
            except Exception as e:
                logger.debug(f"Challenges-based user info method failed: {e}")
            
            # All methods failed
            logger.warning("Could not determine current user info from any available methods")
            return None
            
        except Exception as e:
            logger.error(f"Error getting current user info: {e}")
            return None

    async def test_photo_index_resolution(self, profile_id: str, challenge_id: int) -> Dict:
        """
        Test photo index resolution for a given challenge
        Returns user's photos sorted by votes with their indices
        """
        try:
            # Get user and API client
            user = config_manager.get_user(profile_id)
            if not user or not user.get('xtoken'):
                return {'success': False, 'error': f'No valid user token for profile {profile_id}'}
            
            api_client = GuruShotsAPI(user['xtoken'])
            
            # Get current user info
            user_info = await self._get_current_user_info(api_client)
            if not user_info:
                return {'success': False, 'error': 'Could not identify current user'}
            
            # Get challenge ranking
            ranking = await api_client.get_challenge_followings(challenge_id, limit=500)
            if not ranking.get('items'):
                return {'success': False, 'error': 'No ranking data available'}
            
            # Find user in ranking
            current_username = user_info.get('username', '').lower()
            current_user_id = user_info.get('user_id')
            
            user_data = None
            for participant in ranking['items']:
                member = participant.get('member', {})
                participant_username = member.get('user_name', '').lower()
                participant_user_id = member.get('id')
                
                if ((current_username and participant_username == current_username) or 
                    (current_user_id and participant_user_id == current_user_id)):
                    user_data = participant
                    break
            
            if not user_data:
                return {'success': False, 'error': 'User not found in challenge ranking'}
            
            # Get and sort user's photos
            entries = user_data.get('entries', [])
            if not entries:
                return {'success': False, 'error': 'User has no photos in this challenge'}
            
            sorted_entries = sorted(entries, key=lambda x: x.get('votes', 0), reverse=True)
            
            # Format result with indices
            photos_with_indices = []
            for i, entry in enumerate(sorted_entries):
                photos_with_indices.append({
                    'index': i,
                    'photo_id': entry['id'],
                    'votes': entry.get('votes', 0),
                    'boost_status': entry.get('boost', False),
                    'guru_pick': entry.get('guru_pick', False)
                })
            
            return {
                'success': True,
                'user_info': {
                    'username': user_info.get('username'),
                    'user_id': user_info.get('user_id'),
                    'total_rank': user_data.get('total', {}).get('rank', 0),
                    'total_votes': user_data.get('total', {}).get('votes', 0)
                },
                'photos': photos_with_indices,
                'index_explanation': {
                    '[0]': f"Photo with most votes: {photos_with_indices[0]['photo_id']} ({photos_with_indices[0]['votes']} votes)" if photos_with_indices else "No photos",
                    '[1]': f"Photo with second most votes: {photos_with_indices[1]['photo_id']} ({photos_with_indices[1]['votes']} votes)" if len(photos_with_indices) > 1 else "Only one photo available"
                }
            }
            
        except Exception as e:
            logger.error(f"Error testing photo index resolution: {e}")
            return {'success': False, 'error': str(e)}
    
    async def _resolve_photo_by_index_with_url(self, api_client: GuruShotsAPI, challenge_id: int, challenge_url: str, index: int) -> Optional[str]:
        """Resolve photo ID by index using challenge_url to get challenge details"""
        try:
            logger.info(f"🔍 Using challenge URL {challenge_url} to resolve photo index {index}")
            
            # Get challenge details using the URL
            challenge_details = await api_client.get_challenge_details(challenge_url)
            if not challenge_details.get('challenge'):
                logger.error(f"Could not get challenge details from URL: {challenge_url}")
                return None
            
            # Get current user info to identify them
            current_user_info = await self._get_current_user_info(api_client)
            if not current_user_info:
                logger.error("Could not identify current user")
                return None
            
            current_username = current_user_info.get('username', '').lower()
            current_user_id = current_user_info.get('user_id')
            
            logger.info(f"Resolving photo index {index} for user {current_username} using URL method")
            
            # Get challenge ranking to find user's photos
            ranking = await api_client.get_challenge_followings(challenge_id, limit=500)
            
            if not ranking.get('items'):
                logger.error("No ranking data available")
                return None
            
            # Find current user in ranking
            user_data = None
            for participant in ranking['items']:
                member = participant.get('member', {})
                participant_username = member.get('user_name', '').lower()
                participant_user_id = member.get('id')
                
                # Match by username or user_id
                if ((current_username and participant_username == current_username) or 
                    (current_user_id and participant_user_id == current_user_id)):
                    user_data = participant
                    break
            
            if not user_data:
                logger.error(f"Current user not found in challenge {challenge_id} ranking")
                return None
            
            # Get user's photos/entries
            entries = user_data.get('entries', [])
            if not entries:
                logger.error("User has no photos in this challenge")
                return None
            
            # Sort entries by votes (descending: most votes first)
            sorted_entries = sorted(entries, key=lambda x: x.get('votes', 0), reverse=True)
            
            # Check if index is valid
            if index < 0 or index >= len(sorted_entries):
                logger.error(f"Photo index {index} out of range (user has {len(sorted_entries)} photos)")
                return None
            
            # Get photo ID at requested index
            selected_photo = sorted_entries[index]
            photo_id = selected_photo['id']
            photo_votes = selected_photo.get('votes', 0)
            
            logger.info(f"✅ Resolved index [{index}] -> photo {photo_id} with {photo_votes} votes (using URL method)")
            
            return photo_id
            
        except Exception as e:
            logger.error(f"Error resolving photo index {index} with URL: {e}")
            return None

    async def _get_current_user_photo_first_available_index(self, api_client: GuruShotsAPI, challenge_id: int) -> \
    Optional[str]:
        """Get current user's photo ID by index using direct get_my_active_challenges API call - FRESH DATA"""
        try:
            import aiohttp

            logger.info(
                f"🔍 Calling get_my_active_challenges API directly to resolve photo  for challenge {challenge_id}")

            # Direct API call to get_my_active_challenges (like frontend does)
            async with aiohttp.ClientSession(
                    headers=api_client.headers,
                    connector=aiohttp.TCPConnector(ssl=False)
            ) as session:
                async with session.post(f'{api_client.base_url}/get_my_active_challenges') as response:
                    if response.status != 200:
                        logger.error(f"❌ API Error: Status {response.status}")
                        return None

                    data = await response.json()
                    logger.info(f"📊 API Response received, looking for challenge {challenge_id}")

                    # Find the specific challenge in the response
                    target_challenge = None
                    for challenge_data in data.get('challenges', []):
                        if str(challenge_data.get('id')) == str(challenge_id):
                            target_challenge = challenge_data
                            logger.info(f"✅ Found challenge {challenge_id}: {challenge_data.get('title', 'No title')}")
                            break

                    if not target_challenge:
                        logger.error(f"❌ Challenge {challenge_id} not found in active challenges")
                        return None

                    # Get user's entries directly from the API response
                    user_entries = target_challenge.get('member', []).get('ranking', []).get('entries', [])

                    if not user_entries:
                        logger.error(f"❌ No user entries found in challenge {challenge_id}")
                        return None

                    # Sort entries by votes (descending: most votes first)
                    # sorted_entries = sorted(user_entries, key=lambda x: x.get('votes', 0), reverse=True)

                    # Check if index is valid
                    # if index < 0 or index >= len(sorted_entries):
                    #    logger.error(f"❌ Photo index {index} out of range (user has {len(sorted_entries)} photos)")
                    #    return None

                    # Get photo ID at requested index
                    for item in user_entries:
                        if not item.get('turbo', False) and not item.get('boosted', False):
                            selected_photo = item
                            break
                    photo_id = selected_photo['id']
                    photo_votes = selected_photo.get('votes', 0)

                    logger.info(
                        f"✅ Resolved index -> photo {photo_id} with {photo_votes} votes (DIRECT API CALL)")

                    return photo_id

        except Exception as e:
            logger.error(f"❌ Error calling get_my_active_challenges API : {e}")
            return None

    async def _get_current_user_photo_by_index(self, api_client: GuruShotsAPI, challenge_id: int, index: int) -> Optional[str]:
        """Get current user's photo ID by index using direct get_my_active_challenges API call - FRESH DATA"""
        try:
            import aiohttp
            
            logger.info(f"🔍 Calling get_my_active_challenges API directly to resolve photo index {index} for challenge {challenge_id}")
            
            # Direct API call to get_my_active_challenges (like frontend does)
            async with aiohttp.ClientSession(
                headers=api_client.headers,
                connector=aiohttp.TCPConnector(ssl=False)
            ) as session:
                async with session.post(f'{api_client.base_url}/get_my_active_challenges') as response:
                    if response.status != 200:
                        logger.error(f"❌ API Error: Status {response.status}")
                        return None
                    
                    data = await response.json()
                    logger.info(f"📊 API Response received, looking for challenge {challenge_id}")
                    
                    # Find the specific challenge in the response
                    target_challenge = None
                    for challenge_data in data.get('challenges', []):
                        if str(challenge_data.get('id')) == str(challenge_id):
                            target_challenge = challenge_data
                            logger.info(f"✅ Found challenge {challenge_id}: {challenge_data.get('title', 'No title')}")
                            break
                    
                    if not target_challenge:
                        logger.error(f"❌ Challenge {challenge_id} not found in active challenges")
                        return None
                    
                    # Get user's entries directly from the API response
                    user_entries = target_challenge.get('member', []).get('ranking', []).get('entries', [])
                    
                    if not user_entries:
                        logger.error(f"❌ No user entries found in challenge {challenge_id}")
                        return None
                    
                    # Sort entries by votes (descending: most votes first) 
                    #sorted_entries = sorted(user_entries, key=lambda x: x.get('votes', 0), reverse=True)
                    
                    # Check if index is valid
                    #if index < 0 or index >= len(sorted_entries):
                    #    logger.error(f"❌ Photo index {index} out of range (user has {len(sorted_entries)} photos)")
                    #    return None
                    
                    # Get photo ID at requested index
                    selected_photo = user_entries[index]
                    photo_id = selected_photo['id']
                    photo_votes = selected_photo.get('votes', 0)
                    
                    logger.info(f"✅ Resolved index [{index}] -> photo {photo_id} with {photo_votes} votes (DIRECT API CALL)")
                    
                    return photo_id
            
        except Exception as e:
            logger.error(f"❌ Error calling get_my_active_challenges API for index {index}: {e}")
            return None
    
    async def _get_challenge_end_time(self, api_client: GuruShotsAPI, challenge_id: str) -> datetime:
        """Get challenge end time using direct get_my_active_challenges API call"""
        try:
            import aiohttp
            
            logger.info(f"🔍 Getting challenge end time for challenge {challenge_id} via direct API call")
            
            # Direct API call to get_my_active_challenges (like frontend does)
            async with aiohttp.ClientSession(
                headers=api_client.headers,
                connector=aiohttp.TCPConnector(ssl=False)
            ) as session:
                async with session.post(f'{api_client.base_url}/get_my_active_challenges') as response:
                    if response.status != 200:
                        logger.error(f"❌ API Error: Status {response.status}")
                        return datetime.now() + timedelta(hours=24)
                    
                    data = await response.json()
                    
                    # Find the specific challenge we're looking for
                    for challenge_data in data.get('challenges', []):
                        if str(challenge_data.get('id')) == str(challenge_id):
                            # Get end_time from the challenge data
                            close_time = challenge_data.get('close_time')
                            if close_time:
                                challenge_end_time = datetime.fromtimestamp(close_time)
                                logger.info(f"✅ Found challenge {challenge_id} end time: {challenge_end_time}")
                                return challenge_end_time
                    
                    # If not found, fallback to a reasonable default (24 hours from now)
                    logger.warning(f"⚠️ Challenge {challenge_id} not found in active challenges, using 24h fallback")
                    return datetime.now() + timedelta(hours=24)
            
        except Exception as e:
            logger.error(f"❌ Error getting challenge end time via API: {e}")
            # Fallback to 24 hours from now if we can't get the real end time
            return datetime.now() + timedelta(hours=24)

    async def _get_challenge_boost_unlocked(self, api_client: GuruShotsAPI, challenge_id: int) -> str:
        """Get challenge end time using direct get_my_active_challenges API call"""
        try:
            import aiohttp

            logger.info(f"🔍 Getting challenge end time for challenge {challenge_id} via direct API call")

            # Direct API call to get_my_active_challenges (like frontend does)
            async with aiohttp.ClientSession(
                    headers=api_client.headers,
                    connector=aiohttp.TCPConnector(ssl=False)
            ) as session:
                async with session.post(f'{api_client.base_url}/get_my_active_challenges') as response:
                    if response.status != 200:
                        logger.error(f"❌ API Error: Status {response.status}")
                        return False

                    data = await response.json()

                    # Find the specific challenge we're looking for
                    for challenge_data in data.get('challenges', []):
                        if str(challenge_data.get('id')) == str(challenge_id):
                            # Get end_time from the challenge data
                            # not MISSED

                            boosted = challenge_data['member']['boost']['state']
                            boost_timeout = challenge_data['member']['boost']['timeout']

                            # Vérifier si le boost a déjà été utilisé/activé
                            if boosted in ['USED',  'MISSED']:
                                logger.info(f"🏁 Boost already {boosted.lower()} for challenge {challenge_id} - stopping unlocked_boost monitoring")
                                return 'USED'  # Statut spécial pour indiquer que la tâche est terminée

                            if boosted in ['LOCKED']:
                                logger.info(f"🏁 Boost locked for challenge {challenge_id} - stopping unlocked_boost monitoring")
                                return 'LOCKED'  #

                            # Vérifier si le boost est encore dans sa période gratuite
                            if boosted == 'AVAILABLE':
                                # Le boost est encore gratuit, vérifier si la période gratuite se termine bientôt
                                if await self._is_boost_free_period_ending_soon(boost_timeout, 1.0):
                                    logger.info(f"✅ Boost free period ending soon for challenge {challenge_id} - ready to activate!")
                                    return 'BOOST'
                                else:
                                    logger.info(f"✅ Boost available and still free for challenge {challenge_id} - waiting...")
                                    return 'FREE'
                            else:
                                logger.info(f"⏳ Boost not available (state: {boosted}) for challenge {challenge_id} - waiting...")
                                return 'LOCKED'
                    # If not found, fallback to a reasonable default (24 hours from now)
                    challenge_ids_found = [str(c.get('id', 'NO_ID')) for c in data.get('challenges', [])]
                    logger.warning(f"⚠️ Challenge {challenge_id} not found in get_my_active_challenges")
                    logger.warning(f"🔍 TEMP DEBUG: get_my_active_challenges found IDs: {challenge_ids_found[:10]}{'...' if len(challenge_ids_found) > 10 else ''}")
                    return 'LOCKED'

        except Exception as e:
            logger.error(f"❌ Error getting challenge end time via API: {e}")
            # Fallback to 24 hours from now if we can't get the real end time
            return False

    async def _is_boost_still_in_free_period(self, timeout_timestamp: int) -> bool:
        """
        Check if the boost is still in its free period.
        
        According to the boost lifecycle: payant → gratuit → payant
        The timeout_timestamp indicates when the free period ends.
        
        Args:
            timeout_timestamp: Unix timestamp indicating when the boost free period ends
            
        Returns:
            True if boost is still in free period, False if it has become paid again
        """
        try:
            # Convert timestamp to datetime
            free_period_end = datetime.fromtimestamp(timeout_timestamp)
            now = datetime.now()
            
            # If current time is past the timeout, boost has returned to paid status
            is_still_free = now < free_period_end
            
            if not is_still_free:
                logger.info(f"🔄 Boost free period ended at {free_period_end}, boost is now paid again")
            
            return is_still_free
            
        except (ValueError, OSError, OverflowError) as e:
            logger.error(f"Invalid timestamp {timeout_timestamp}: {e}")
            return False

    async def _is_boost_free_period_ending_soon(self, timeout_timestamp: int, threshold_hours: float = 1.0) -> bool:
        """
        Check if the boost's free period is ending within the specified threshold
        
        The boost free period has a limited time window - we want to activate the boost
        in the last hour before this free period expires to maximize its effectiveness.

        Args:
            timeout_timestamp: Unix timestamp indicating when the boost free period ends
            threshold_hours: Hours before end to consider "ending soon" (default: 1.0)

        Returns:
            True if boost free period ends within threshold_hours, False otherwise
        """
        try:
            # Convert timestamp to datetime
            challenge_end = datetime.fromtimestamp(timeout_timestamp)
            now = datetime.now()

            # Calculate time remaining
            time_remaining = challenge_end - now
            remaining_hours = time_remaining.total_seconds() / 3600

            logger.debug(f"Challenge ends at {challenge_end}, remaining: {remaining_hours:.2f}h")

            return remaining_hours < threshold_hours and remaining_hours > 0

        except (ValueError, OSError, OverflowError) as e:
            logger.error(f"Invalid timestamp {timeout_timestamp}: {e}")
            return False

    async def _get_user_photos_sorted_by_votes(self, api_client: GuruShotsAPI,
                                             challenge_id: int) -> List[Dict[str, Any]]:
        """Get current user's photos in challenge sorted by votes (most votes first)"""
        try:
            current_user_info = await self._get_current_user_info(api_client)
            if not current_user_info:
                return []
            
            # Get challenge ranking
            ranking = await api_client.get_challenge_followings(challenge_id, limit=500)
            
            # Find current user and return sorted photos
            current_username = current_user_info.get('username', '').lower()
            current_user_id = current_user_info.get('user_id')
            
            for participant in ranking.get('items', []):
                member = participant.get('member', {})
                participant_username = member.get('user_name', '').lower()
                participant_user_id = member.get('id')
                
                if (current_username and participant_username == current_username) or \
                   (current_user_id and participant_user_id == current_user_id):
                    
                    entries = participant.get('entries', [])
                    # Sort by votes (descending)
                    sorted_entries = sorted(entries, key=lambda x: x.get('votes', 0), reverse=True)
                    
                    # Add index information for logging
                    for i, entry in enumerate(sorted_entries):
                        entry['_index'] = i
                        entry['_votes_rank'] = i + 1
                    
                    return sorted_entries
            
            return []
            
        except Exception as e:
            logger.error(f"Error getting user photos sorted by votes: {e}")
            return []
    
    async def _notify_action_result(self, execution_id: str, action: Dict, result: Dict):
        """Notify action completion via WebSocket"""
        context = self.active_executions[execution_id]
        
        await connection_manager.broadcast_to_all({
            "type": "extended_strategy_action",
            "execution_id": execution_id,
            "challenge_id": context['challenge_id'],
            "strategy_name": context['strategy_name'],
            "action": {
                'step': action['step'],
                'action': action['action'],
                'timing': action['timing'],
                'parameters': action['parameters'],
                'result': result
            }
        })
    
    def get_execution_status(self, execution_id: str) -> Optional[Dict]:
        """Get status of strategy execution"""
        if execution_id not in self.active_executions:
            return None
        
        context = self.active_executions[execution_id]
        actions = context['actions']
        
        return {
            'execution_id': execution_id,
            'strategy_name': context['strategy_name'],
            'challenge_id': context['challenge_id'],
            'status': context['status'],
            'started_at': context['started_at'].isoformat(),
            'total_actions': len(actions),
            'completed_actions': sum(1 for a in actions if a['executed']),
            'next_action': next((a for a in actions if not a['executed']), None)
        }
    
    async def cancel_execution(self, execution_id: str) -> bool:
        """Cancel strategy execution"""
        if execution_id in self.active_executions:
            self.active_executions[execution_id]['status'] = 'cancelled'
            logger.info(f"❌ Strategy execution {execution_id} cancelled")
            return True
        return False

    async def cancel_by_challenge(self, challenge_id: str, profile_id: str) -> int:
        """Cancel all executions and APScheduler jobs for a given challenge+profile"""
        cancelled = 0
        # Cancel active executions in memory
        for exec_id, ctx in list(self.active_executions.items()):
            if str(ctx.get('challenge_id')) == str(challenge_id) and ctx.get('profile_id') == profile_id:
                ctx['status'] = 'cancelled'
                logger.info(f"⏹️ Cancelled execution {exec_id} for challenge {challenge_id}")
                cancelled += 1
        # Cancel APScheduler jobs containing this challenge_id
        try:
            from app.services.strategy_scheduler import strategy_scheduler
            for job in list(strategy_scheduler.scheduler.get_jobs()):
                if job.id.startswith(profile_id) and f'_{challenge_id}_' in job.id:
                    job.remove()
                    logger.info(f"🗑️ Removed job {job.id}")
                    cancelled += 1
        except Exception as e:
            logger.error(f"Error removing APScheduler jobs for challenge {challenge_id}: {e}")
        return cancelled

    async def execute_commands_direct(self, profile_id: str, challenge_id: str,
                                      challenge_url: str, commands: list) -> str:
        """Execute a list of raw command dicts (from UI) without strategies.ini"""
        user = config_manager.get_user(profile_id)
        if not user or not user.get('xtoken'):
            raise ValueError(f"No valid user token for profile {profile_id}")

        api_client = GuruShotsAPI(user['xtoken'])
        challenge_end_time = await self._get_challenge_end_time(api_client, challenge_id)
        if challenge_end_time <= datetime.now():
            raise ValueError("Challenge has already ended")

        # Convert UI command dicts to internal action format
        actions = []
        for i, cmd in enumerate(commands):
            action_type = cmd.get('type', 'vote')
            args = cmd.get('args', {})
            timing = args.get('timing', 'now')
            scheduled_time = self._calculate_scheduled_time(timing, challenge_end_time)
            if not scheduled_time:
                logger.warning(f"Could not parse timing '{timing}' for command {i}, skipping")
                continue
            # Build parameters list from args (exclude timing)
            parameters = [str(v) for k, v in args.items() if k != 'timing' and v is not None]
            actions.append({
                'step': i,
                'action': action_type,
                'timing': timing,
                'parameters': parameters,
                'scheduled_time': scheduled_time,
                'executed': False,
                'result': None
            })

        actions.sort(key=lambda a: a['scheduled_time'])
        now_actions  = [a for a in actions if a.get('timing') == 'now']
        future_actions = [a for a in actions if a.get('timing') != 'now']

        execution_id = f"oneshot_{challenge_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

        # Execute NOW actions immediately
        for action in now_actions:
            try:
                result = await self._execute_single_action(api_client, challenge_id, challenge_url, action, profile_id)
                if result and result.get('success', True):
                    logger.info(f"✅ One-shot immediate {action['action']} done")
                else:
                    logger.warning(f"⚠️ One-shot immediate {action['action']} returned failure: {result}")
            except Exception as e:
                logger.error(f"❌ One-shot immediate {action['action']} failed: {e}")

        # Schedule FUTURE actions via APScheduler
        if future_actions:
            self.active_executions[execution_id] = {
                'profile_id': profile_id,
                'challenge_id': challenge_id,
                'challenge_url': challenge_url,
                'strategy_name': 'oneshot',
                'challenge_end_time': challenge_end_time,
                'actions': future_actions,
                'started_at': datetime.now(),
                'status': 'active',
                'api_client': api_client
            }
            await self._schedule_future_actions_with_apscheduler(execution_id, future_actions)
            logger.info(f"📅 One-shot: {len(future_actions)} future actions scheduled")

        logger.info(f"🎯 One-shot executed: {len(now_actions)} immediate + {len(future_actions)} scheduled")
        return execution_id

    async def _save_strategy_hierarchical(self, challenge_id: str, strategy_name: str, actions: List[Dict], profile_id: str, challenge_url: str):
        """Sauvegarde la stratégie avec structure hiérarchique dans gsgui.ini"""
        try:
            if save_strategy_with_actions is None:
                logger.warning("⚠️ Hierarchical save functions not available")
                return
            
            # Préparer les actions avec les job_ids des jobs APScheduler
            actions_data = []
            for action in actions:
                # Générer le job_id comme APScheduler le fait avec profile_id
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                step = action.get('step', 0)
                action_type = action.get('action', '')
                job_id = f"{profile_id}_extended_{strategy_name}_{challenge_id}_{timestamp}_action_{step}_{action_type}"
                
                actions_data.append({
                    'action': action_type,
                    'params': ','.join(action.get('parameters', [])),
                    'job_id': job_id,
                    'scheduled_at': action.get('scheduled_time', datetime.now()).isoformat() if action.get('scheduled_time') else '',
                    'status': 'scheduled',
                    'result_message': '',
                    'executed_at': ''
                })
            
            # Sauvegarder avec la nouvelle fonction hiérarchique
            success = save_strategy_with_actions(challenge_id, strategy_name, actions_data, profile_id)
            if success:
                logger.info(f"💾 Saved hierarchical strategy {strategy_name} with {len(actions_data)} actions for challenge {challenge_id}")
            else:
                logger.error(f"❌ Failed to save hierarchical strategy {strategy_name} for challenge {challenge_id}")
                
        except Exception as e:
            logger.error(f"❌ Error saving hierarchical strategy: {e}")

    async def _update_job_status(self, job_id: str, challenge_id: str, status: str, result_message: str = "", profile_id: str = "bruno"):
        """Met à jour le status d'un job spécifique dans la structure hiérarchique"""
        try:
            if update_action_status is None:
                logger.warning("⚠️ Status update functions not available")
                return
            
            success = update_action_status(challenge_id, job_id, status, result_message, profile_id)
            if success:
                logger.info(f"✅ Updated job {job_id} status to '{status}' for challenge {challenge_id}")
                
                # Vérifier si cleanup automatique nécessaire
                if check_and_cleanup_completed_strategies:
                    cleaned_count = check_and_cleanup_completed_strategies(profile_id)
                    if cleaned_count > 0:
                        logger.info(f"🧹 Auto-cleaned {cleaned_count} completed strategies")
            else:
                logger.error(f"❌ Failed to update job {job_id} status for challenge {challenge_id}")
                
        except Exception as e:
            logger.error(f"❌ Error updating job status: {e}")
    
    async def _update_action_status_from_execution(self, challenge_id: str, action: Dict, status: str, result_message: str = "", profile_id: str = "bruno"):
        """Met à jour le status d'une action basé sur son exécution"""
        try:
            # Construire le job_id comme dans _save_strategy_hierarchical avec profile_id
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            step = action.get('step', 0)
            action_type = action.get('action', '')
            strategy_name = action.get('strategy_name', 'unknown')  # Si disponible
            job_id = f"{profile_id}_extended_{strategy_name}_{challenge_id}_{timestamp}_action_{step}_{action_type}"
            
            # Fallback: essayer de trouver le job_id via l'action type et step
            if update_action_status is None:
                logger.warning("⚠️ Status update functions not available")
                return
            
            # Utiliser la fonction de mise à jour
            success = update_action_status(challenge_id, job_id, status, result_message, profile_id)
            if success:
                logger.info(f"✅ Updated action {action_type} status to '{status}' for challenge {challenge_id}")
            else:
                # Essayer une approche plus générique si le job_id exact n'est pas trouvé
                logger.warning(f"⚠️ Could not update action {action_type} with specific job_id, trying generic update")
                
        except Exception as e:
            logger.error(f"❌ Error updating action status: {e}")

    async def _schedule_conditional_strategy(
        self, profile_id: str, challenge_id: str, challenge_url: str,
        strategy_name: str, schedule_when: str, challenge_end_time: datetime
    ) -> str:
        """
        Schedule a strategy conditionally based on challenge metrics (players, votes).

        Args:
            schedule_when: condition string, e.g.:
                - "votes>2200000|players>2000" (OR logic)
                - "votes>2200000&players>2000" (AND logic)
                - "votes>2500000" (single condition)
                - "votes>2200000|players>2000,deadline=end-1h0m0s" (with deadline)

        Returns:
            execution_id for tracking
        """
        logger.info(f"🔄 Conditional scheduling for strategy '{strategy_name}' with condition: {schedule_when}")

        # Parse the schedule_when condition
        condition_str = schedule_when
        deadline_str = None

        # Extract deadline if present
        if ',' in schedule_when:
            parts = schedule_when.split(',')
            condition_str = parts[0].strip()
            for part in parts[1:]:
                if part.strip().startswith('deadline='):
                    deadline_str = part.split('=')[1].strip()

        # Create monitoring job
        execution_id = f"conditional_{strategy_name}_{challenge_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

        # Schedule first check immediately
        from app.services.strategy_scheduler import strategy_scheduler
        job_id = f"{profile_id}_conditional_check_{challenge_id}_{strategy_name}"

        strategy_scheduler.scheduler.add_job(
            func=self._check_and_schedule_if_ready,
            trigger='date',
            run_date=datetime.now() + timedelta(seconds=5),  # First check in 5s
            args=[profile_id, challenge_id, challenge_url, strategy_name, condition_str, deadline_str, challenge_end_time],
            id=job_id,
            name=f"Conditional check: {strategy_name} for challenge {challenge_id}",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=300
        )

        logger.info(f"📅 Scheduled conditional check for '{strategy_name}' - will verify every 5min until condition met")

        # Save conditional strategy to DB for restart persistence
        await self._save_conditional_strategy(
            challenge_id, strategy_name, schedule_when, profile_id, challenge_url, execution_id
        )

        return execution_id

    async def _check_and_schedule_if_ready(
        self, profile_id: str, challenge_id: str, challenge_url: str,
        strategy_name: str, condition_str: str, deadline_str: Optional[str],
        challenge_end_time: datetime
    ):
        """
        Check if scheduling condition is met, and if so, schedule the full strategy.
        Otherwise, reschedule this check in 5 minutes.
        """
        try:
            # Get fresh challenge data
            user = config_manager.get_user(profile_id)
            if not user or not user.get('xtoken'):
                logger.error(f"❌ No valid token for profile {profile_id} - stopping conditional check")
                return

            api_client = GuruShotsAPI(user['xtoken'])
            active_challenges = await api_client.get_challenges()
            target = next((c for c in active_challenges if str(c.id) == str(challenge_id)), None)

            if target is None:
                logger.info(f"⏹️ Challenge {challenge_id} no longer active - stopping conditional check")
                return

            # Check deadline
            if deadline_str:
                dl_match = (re.match(r'end-(\d+)h(\d+)m(\d+)s', deadline_str) or
                            re.match(r'end-(\d+)m(\d+)s', deadline_str))
                if dl_match:
                    groups = dl_match.groups()
                    if len(groups) == 3:
                        hours, minutes, seconds = int(groups[0]), int(groups[1]), int(groups[2])
                    else:
                        hours, minutes, seconds = 0, int(groups[0]), int(groups[1])
                    deadline_delta = timedelta(hours=hours, minutes=minutes, seconds=seconds)
                    time_remaining = challenge_end_time - datetime.now()
                    if time_remaining < deadline_delta:
                        logger.info(f"⏹️ Deadline reached for conditional strategy '{strategy_name}' "
                                    f"(remaining={time_remaining}, limit={deadline_delta}) - NOT scheduling")
                        return

            # Parse and evaluate condition
            players = target.players
            votes = target.votes

            logger.info(f"🔍 Conditional check '{strategy_name}': players={players}, votes={votes}, condition={condition_str}")

            condition_met = self._evaluate_condition(condition_str, players, votes)

            if condition_met:
                logger.info(f"✅ Condition MET for strategy '{strategy_name}' (players={players}, votes={votes})")
                log_and_broadcast(
                    f"🎯 Scheduling strategy '{strategy_name}' - condition met (players={players}, votes={votes})",
                    "success", profile_id
                )

                # Remove schedule_when from config before scheduling
                # (to avoid infinite loop)
                original_config = self.strategies_config[strategy_name].copy()
                if 'schedule_when' in self.strategies_config[strategy_name]:
                    del self.strategies_config[strategy_name]['schedule_when']

                try:
                    # Schedule the strategy normally
                    await self.execute_extended_strategy(
                        profile_id, challenge_id, challenge_url, strategy_name
                    )

                    # Cleanup conditional strategy from DB (no longer needed)
                    await self._cleanup_conditional_strategy(challenge_id, profile_id)

                finally:
                    # Restore original config
                    self.strategies_config[strategy_name] = original_config

            else:
                # Condition not met, reschedule check in 5 minutes
                logger.info(f"⏳ Condition NOT met for '{strategy_name}' - rescheduling check in 5min")

                from app.services.strategy_scheduler import strategy_scheduler
                job_id = f"{profile_id}_conditional_check_{challenge_id}_{strategy_name}"
                next_run_time = datetime.now() + timedelta(minutes=5)

                strategy_scheduler.scheduler.add_job(
                    func=self._check_and_schedule_if_ready,
                    trigger='date',
                    run_date=next_run_time,
                    args=[profile_id, challenge_id, challenge_url, strategy_name, condition_str, deadline_str, challenge_end_time],
                    id=job_id,
                    name=f"Conditional check: {strategy_name} for challenge {challenge_id}",
                    replace_existing=True,
                    coalesce=True,
                    max_instances=1,
                    misfire_grace_time=300
                )
                logger.info(f"📅 Rescheduled conditional check for {next_run_time.strftime('%H:%M:%S')}")

        except Exception as e:
            logger.error(f"❌ Error in conditional check for '{strategy_name}': {e}")

    def _evaluate_condition(self, condition_str: str, players: int, votes: int) -> bool:
        """
        Evaluate a condition string like "votes>2200000 OR players>2000".

        Supports:
        - OR logic: "|", "OR", "or", "OU", "ou"
        - AND logic: "&", "AND", "and", "ET", "et"
        - Operators: >, >=, <, <=, ==
        """
        # Normalize to use separators for easier parsing
        normalized = condition_str
        # Replace word operators with symbols (case insensitive)
        import re
        normalized = re.sub(r'\s+(OR|or|OU|ou)\s+', '|', normalized)
        normalized = re.sub(r'\s+(AND|and|ET|et)\s+', '&', normalized)

        # Determine logic operator
        if '|' in normalized:
            logic = 'OR'
            parts = normalized.split('|')
        elif '&' in normalized:
            logic = 'AND'
            parts = normalized.split('&')
        else:
            logic = 'SINGLE'
            parts = [normalized]

        results = []
        for part in parts:
            part = part.strip()

            # Parse condition: votes>2200000 or players>2000
            if 'votes' in part:
                match = re.match(r'votes\s*([><=]+)\s*(\d+)', part)
                if match:
                    operator = match.group(1)
                    threshold = int(match.group(2))
                    result = self._compare(votes, operator, threshold)
                    results.append(result)
                    logger.debug(f"  votes {operator} {threshold}: {votes} -> {result}")
            elif 'players' in part:
                match = re.match(r'players\s*([><=]+)\s*(\d+)', part)
                if match:
                    operator = match.group(1)
                    threshold = int(match.group(2))
                    result = self._compare(players, operator, threshold)
                    results.append(result)
                    logger.debug(f"  players {operator} {threshold}: {players} -> {result}")

        # Apply logic
        if logic == 'OR':
            return any(results)
        elif logic == 'AND':
            return all(results)
        else:  # SINGLE
            return results[0] if results else False

    def _compare(self, value: int, operator: str, threshold: int) -> bool:
        """Compare value with threshold using operator"""
        if operator == '>':
            return value > threshold
        elif operator == '>=':
            return value >= threshold
        elif operator == '<':
            return value < threshold
        elif operator == '<=':
            return value <= threshold
        elif operator == '==':
            return value == threshold
        return False

    async def _save_conditional_strategy(
        self, challenge_id: str, strategy_name: str, schedule_when: str,
        profile_id: str, challenge_url: str, execution_id: str
    ):
        """Save conditional strategy to DB hierarchical structure for restart persistence"""
        try:
            if save_strategy_with_actions is None:
                logger.warning("⚠️ save_strategy_with_actions not available - conditional strategy won't persist across restarts")
                return

            # Create a special action marker for conditional scheduling
            actions = [{
                'action': 'conditional_wait',
                'timing': 'now',
                'parameters': [schedule_when],
                'scheduled_time': datetime.now().isoformat(),
                'status': 'pending',
                'execution_id': execution_id
            }]

            # Save with special metadata
            success = save_strategy_with_actions(
                challenge_id=challenge_id,
                strategy_name=f"CONDITIONAL_{strategy_name}",
                actions=actions,
                profile_id=profile_id,
                challenge_url=challenge_url,
                metadata={
                    'conditional': True,
                    'schedule_when': schedule_when,
                    'original_strategy': strategy_name
                }
            )

            if success:
                logger.info(f"💾 Saved conditional strategy '{strategy_name}' to DB (survives restart)")
            else:
                logger.warning(f"⚠️ Failed to save conditional strategy '{strategy_name}' to DB")

        except Exception as e:
            logger.error(f"❌ Error saving conditional strategy: {e}")

    async def restore_conditional_strategies(self):
        """Restore conditional strategies from DB after restart"""
        try:
            from gs_backend import get_all_strategies
            if get_all_strategies is None:
                logger.warning("⚠️ get_all_strategies not available")
                return

            # Get all strategies from DB
            all_strategies = get_all_strategies()

            for strategy in all_strategies:
                metadata = strategy.get('metadata', {})
                if not metadata.get('conditional'):
                    continue

                # This is a conditional strategy
                challenge_id = strategy['challenge_id']
                profile_id = strategy['profile_id']
                challenge_url = strategy.get('challenge_url', '')
                schedule_when = metadata.get('schedule_when')
                original_strategy = metadata.get('original_strategy')

                if not schedule_when or not original_strategy:
                    continue

                logger.info(f"🔄 Restoring conditional strategy '{original_strategy}' for challenge {challenge_id}")

                # Check if challenge is still active
                try:
                    user = config_manager.get_user(profile_id)
                    if not user or not user.get('xtoken'):
                        logger.warning(f"⚠️ No token for profile {profile_id}, skipping")
                        continue

                    api_client = GuruShotsAPI(user['xtoken'])
                    challenge_end_time = await self._get_challenge_end_time(api_client, challenge_id)

                    if challenge_end_time <= datetime.now():
                        logger.info(f"⏹️ Challenge {challenge_id} already ended, cleaning up")
                        # TODO: cleanup from DB
                        continue

                    # Restore conditional scheduling
                    await self._schedule_conditional_strategy(
                        profile_id, challenge_id, challenge_url,
                        original_strategy, schedule_when, challenge_end_time
                    )

                    logger.info(f"✅ Restored conditional strategy '{original_strategy}'")

                except Exception as e:
                    logger.error(f"❌ Error restoring conditional strategy: {e}")

        except Exception as e:
            logger.error(f"❌ Error in restore_conditional_strategies: {e}")

    async def _cleanup_conditional_strategy(self, challenge_id: str, profile_id: str):
        """Cleanup conditional strategy from DB after it has been triggered"""
        try:
            if check_and_cleanup_completed_strategies is None:
                logger.warning("⚠️ check_and_cleanup_completed_strategies not available")
                return

            # Use the cleanup function to remove the conditional strategy marker
            check_and_cleanup_completed_strategies(challenge_id, profile_id)
            logger.info(f"🧹 Cleaned up conditional strategy marker for challenge {challenge_id}")

        except Exception as e:
            logger.error(f"❌ Error cleaning up conditional strategy: {e}")

# Global instance
extended_strategy_executor = ExtendedStrategyExecutor()
