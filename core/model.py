# core/model.py

import logging
import os
import json
from typing import List, Optional, Tuple, Dict
from datetime import datetime
from pathlib import Path 
import re
# Imports depuis la nouvelle structure
from core.data_models import *
from core.database import DatabaseManager
from core.validation import DataValidator
from core.services import ImportExportService, BitcoinAPIService

logger = logging.getLogger(__name__)

class BudgetModel(Observable):
    def get_budget_plan(self):
        if not self.mois_actuel:
            raise ValueError('Sélectionnez un mois.')
        raw = self._db_manager.get_config(f'budget_plan:{self.mois_actuel.id}')
        return json.loads(raw) if raw else {'savings_goal': 0, 'limits': {}}

    def save_budget_plan(self, plan):
        if not self.mois_actuel:
            raise ValueError('Sélectionnez un mois.')
        self._db_manager.save_config(
            f'budget_plan:{self.mois_actuel.id}', json.dumps(plan), strict=True)

    def get_planning_expenses(self):
        """Retourne toutes les opérations, indépendamment des filtres de la vue."""
        return list(self._depenses)

    def __init__(self, db_manager: DatabaseManager, validator: DataValidator, 
                 import_export_service: ImportExportService, api_service: BitcoinAPIService):
        super().__init__()
        self._db_manager = db_manager
        self._validator = validator
        self._import_export_service = import_export_service
        self._api_service = api_service

        self._displayed_depenses: List[Depense] = []  # AJOUT
        self._current_search_term: str = "" 
        self._current_search_date_min: Optional[dict] = None
        self._current_search_date_max: Optional[dict] = None
        self._current_search_amount_min: Optional[float] = None # NOUVEAU
        self._current_search_amount_max: Optional[float] = None # NOUVEAU
        

        self.mois_actuel: Optional[Mois] = None
        self._depenses: List[Depense] = []
        self._current_sort_key: str = "date_desc"
        self._current_secondary_sort_key: Optional[str] = None
        self.categories = ["Revenue", "Alimentation", "Logement", "Transport", "Loisirs", "Santé", "Factures", "Shopping", "Épargne", "Tabac", "Retrait", "Paiement carte", "Autres"]
    
    # --- NOUVELLE MÉTHODE PUBLIQUE ---
    
    def filter_depenses(self, search_text: str, search_date_min: str, search_date_max: str, search_amount_min: str, search_amount_max: str):
        """Met à jour les critères de recherche (nom, dates et montants) et rafraîchit la liste affichée."""
        self._current_search_term = search_text.lower()
        self._current_search_date_min = self._parse_search_date(search_date_min)
        self._current_search_date_max = self._parse_search_date(search_date_max)
        try:
            # Convertir les montants en float pour le filtrage
            if search_amount_min:
                self._current_search_amount_min = float(search_amount_min.replace(',', '.'))
            else:
                self._current_search_amount_min = None
            
            if search_amount_max:
                self._current_search_amount_max = float(search_amount_max.replace(',', '.'))
            else:
                self._current_search_amount_max = None
        except (ValueError, AttributeError):
            # Si la saisie n'est pas un nombre valide, ignorer les filtres de montant
            self._current_search_amount_min = None
            self._current_search_amount_max = None

        self._refresh_displayed_expenses()

    def _parse_search_date(self, date_text: str) -> Optional[dict]:
        """Convertit une date de recherche en dictionnaire partiel ou complet.

        Retourne None si la date est invalide ou aucun élément valable n'est présent.
        Les dates sans année sont validées dans l'année courante, comme les bornes.
        - jour seulement : {'day': dd, 'month': None, 'year': None, 'is_full_date': False}
        - jour+mois : {'day': dd, 'month': mm, 'year': None, 'is_full_date': False}
        - date complète : {'day': dd, 'month': mm, 'year': yyyy, 'is_full_date': True}
        """
        if not date_text:
            return None

        cleaned = date_text.strip()
        if not cleaned or set(cleaned) <= {'_', '/'}:
            return None

        parts = cleaned.split('/')
        if len(parts) != 3:
            return None

        day_text, month_text, year_text = parts
        parsed = {
            'day': None,
            'month': None,
            'year': None,
            'is_full_date': False
        }

        if day_text.isdigit():
            day = int(day_text)
            if 1 <= day <= 31:
                parsed['day'] = day
            else:
                return None
        else:
            return None

        if month_text.isdigit():
            month = int(month_text)
            if 1 <= month <= 12:
                parsed['month'] = month
            else:
                return None

        if year_text.isdigit() and len(year_text) == 4:
            if parsed['month'] is None:
                return None
            parsed['year'] = int(year_text)
            parsed['is_full_date'] = True

        if parsed['month'] is not None:
            year = parsed['year'] if parsed['is_full_date'] else datetime.now().year
            try:
                datetime(year, parsed['month'], parsed['day'])
            except ValueError:
                return None

        return parsed


    # --- NOUVELLE MÉTHODE PRIVÉE ---
    def _calculate_summary_for_list(self, expense_list: List[Depense], salaire_override: float = None) -> Dict[str, float]:
        """
        Calcule les totaux pour une liste de dépenses/revenus fournie.
        Peut accepter un salaire optionnel pour les calculs en direct depuis l'interface.
        """
        total_depenses_affiches = sum(d.montant for d in expense_list if not d.est_credit)
        total_effectue_affiches = sum(d.montant for d in expense_list if d.effectue and not d.est_credit)
        total_emprunte_affiches = sum(d.montant for d in expense_list if d.emprunte)
        total_depenses_fixes_affiches = sum(d.montant for d in expense_list if not d.est_credit and d.est_fixe)
        nombre_lignes_affiches = len(expense_list)

        total_revenus_liste = sum(d.montant for d in expense_list if d.est_credit)

        reste_apres_fixes = total_revenus_liste - total_depenses_fixes_affiches

         # --- AJOUT : Calculer le nombre de dépenses et de revenus ---
        count_depenses = sum(1 for d in expense_list if not d.est_credit)
        count_revenus = sum(1 for d in expense_list if d.est_credit)
        # Utilise le salaire "override" s'il est fourni, sinon celui du modèle
        salaire_du_mois = self.salaire if salaire_override is None else salaire_override
        
        argent_restant_affiche = total_revenus_liste - total_depenses_affiches

        return {
            "nombre_depenses": nombre_lignes_affiches,
            "total_depenses": total_depenses_affiches,
            "total_effectue": total_effectue_affiches,
            "total_non_effectue": total_depenses_affiches - total_effectue_affiches,
            "total_emprunte": total_emprunte_affiches,
            "total_depenses_fixes": total_depenses_fixes_affiches,
            "total_revenus": total_revenus_liste,
            "argent_restant": argent_restant_affiche,
            "count_depenses": count_depenses,
            "count_revenus": count_revenus,
            "reste_apres_fixes": reste_apres_fixes
        }

    def _refresh_displayed_expenses(self):
        """
        Applique les filtres (nom ET date) et le tri actuels à la liste des dépenses
        et notifie la vue pour qu'elle se mette à jour.
        """
        # --- NOUVELLE LOGIQUE DE FILTRAGE EN CHAÎNE ---
        # 1. On part toujours de la liste complète comme source
        temp_list = self._depenses.copy()

        # 2. On applique le filtre par nom, s'il y a un terme de recherche
        if self._current_search_term:
            temp_list = [
                d for d in temp_list 
                if self._current_search_term in d.nom.lower()
            ]

        # 3. NOUVEAU: Filtre par date min/max
        if self._current_search_date_min is not None or self._current_search_date_max is not None:
            temp_filtered = []
            for d in temp_list:
                try:
                    expense_date = datetime.strptime(d.date_depense, '%d/%m/%Y')
                except (ValueError, TypeError):
                    continue

                if self._current_search_date_min is not None:
                    min_filter = self._current_search_date_min
                    if min_filter['is_full_date'] and min_filter['year'] is not None:
                        min_date = datetime(min_filter['year'], min_filter['month'], min_filter['day'])
                    elif min_filter['month'] is not None:
                        min_date = datetime(datetime.now().year, min_filter['month'], min_filter['day'])
                    else:
                        min_date = datetime(datetime.now().year, 1, min_filter['day'])
                    if expense_date < min_date:
                        continue

                if self._current_search_date_max is not None:
                    max_filter = self._current_search_date_max
                    if max_filter['is_full_date'] and max_filter['year'] is not None:
                        max_date = datetime(max_filter['year'], max_filter['month'], max_filter['day'])
                    elif max_filter['month'] is not None:
                        max_date = datetime(datetime.now().year, max_filter['month'], max_filter['day'])
                    else:
                        max_date = datetime(datetime.now().year, 12, 31)
                    if expense_date > max_date:
                        continue

                temp_filtered.append(d)

            temp_list = temp_filtered

        # 3. NOUVEAU: Filtre par montant (intervalle)
        # Si un des deux champs est rempli, on filtre
        if self._current_search_amount_min is not None or self._current_search_amount_max is not None:
            temp_list = [
                d for d in temp_list
                if (self._current_search_amount_min is None or d.montant >= self._current_search_amount_min) and
                   (self._current_search_amount_max is None or d.montant <= self._current_search_amount_max)
            ]

        
        # 4. Tri de la liste (filtrée ou non). Le tri secondaire est appliqué
        # en premier : le tri principal reste donc prioritaire et le second
        # départage uniquement les opérations ex aequo.
        sort_key = self._current_sort_key
        secondary_sort_key = self._current_secondary_sort_key
        try:
            for current_sort_key in (secondary_sort_key, sort_key):
                if not current_sort_key:
                    continue
                if current_sort_key == "montant_desc":
                    temp_list.sort(key=lambda d: d.montant, reverse=True)
                elif current_sort_key == "montant_asc":
                    temp_list.sort(key=lambda d: d.montant)
                elif current_sort_key == "date_desc":
                    temp_list.sort(key=lambda d: datetime.strptime(d.date_depense, '%d/%m/%Y'), reverse=True)
                elif current_sort_key == "date_asc":
                    temp_list.sort(key=lambda d: datetime.strptime(d.date_depense, '%d/%m/%Y'))
                elif current_sort_key == "nom_asc":
                    temp_list.sort(key=lambda d: d.nom.lower())
                elif current_sort_key == "nom_desc":
                    temp_list.sort(key=lambda d: d.nom.lower(), reverse=True)
                elif current_sort_key == "categorie_asc":
                    temp_list.sort(key=lambda d: d.categorie.lower())
                elif current_sort_key == "categorie_desc":
                    temp_list.sort(key=lambda d: d.categorie.lower(), reverse=True)
                elif current_sort_key == "effectue_desc":
                    temp_list.sort(key=lambda d: d.effectue, reverse=True)
                elif current_sort_key == "effectue_asc":
                    temp_list.sort(key=lambda d: d.effectue)
                elif current_sort_key == "est_fixe_desc":
                    temp_list.sort(key=lambda d: d.est_fixe, reverse=True)
                elif current_sort_key == "type":
                    temp_list.sort(key=lambda d: (not d.est_credit, d.nom))
                else:
                    temp_list.sort(
                        key=lambda d: datetime.strptime(d.date_depense, '%d/%m/%Y'),
                        reverse=True
                    )
        except (ValueError, TypeError) as e:
            logger.error(f"Erreur de tri lors du rafraîchissement: {e}")

        # Mise à jour de la liste qui sera affichée
        self._displayed_depenses = temp_list
        
        # 5. Calcul du résumé pour la liste filtrée et triée
        summary_for_display = self._calculate_summary_for_list(self._displayed_depenses)
        
        # 6. Notification à la vue avec un paquet de données complet
        update_data = {
            'expenses': self._displayed_depenses,
            'summary': summary_for_display
        }
        self.notify_observers('display_updated', update_data)

    def get_nombre_depenses(self) -> int:
        """Retourne le nombre total de dépenses pour le mois actuel."""
        return len(self._depenses)
    
    def get_bitcoin_price(self) -> Result:
        """Délègue l'appel API au service concerné."""
        return self._api_service.get_price()

    def get_total_revenus(self) -> float:
        """Retourne le total des revenus (opérations de crédit)."""
        return sum(d.montant for d in self._depenses if d.est_credit)

    def get_total_depenses_fixes(self) -> float:
        """Retourne le total des dépenses marquées comme fixes."""
        return sum(d.montant for d in self._depenses if not d.est_credit and d.est_fixe)


    def remove_expense_by_id(self, depense_id: int) -> Result:
        """Supprime une dépense en utilisant son ID unique."""
        try:
            # On supprime d'abord de la base de données
            self._db_manager.delete_depense(depense_id)

            # Ensuite, on met à jour notre liste en mémoire
            # On cherche l'index de la dépense avec cet ID pour la notifier à la vue
            index_to_remove = -1
            for i, dep in enumerate(self._depenses):
                if dep.id == depense_id:
                    index_to_remove = i
                    break
            
            if index_to_remove != -1:
                self._depenses.pop(index_to_remove)

            # CORRECTION : On trouve aussi l'index dans la liste affichée
            index_displayed = -1
            for i, dep in enumerate(self._displayed_depenses):
                if dep.id == depense_id:
                    index_displayed = i
                    break
            
            if index_displayed != -1:
                self._displayed_depenses.pop(index_displayed)
                # On notifie avec l'index de la liste AFFICHÉE
                self.notify_observers('expense_removed', {'index': index_displayed})
            
            return Result.success("Dépense supprimée")
        except DatabaseError as e:
            return Result.error(str(e))

    def initialize_backend(self):
        """Initialise les composants du backend."""
        if not self._db_manager:
            self._db_manager = DatabaseManager(self._get_database_path())
            self._validator = DataValidator()
            self._import_export_service = ImportExportService(self._db_manager)
            logger.info("Backend initialisé.")

    def _get_database_path(self) -> Path:
        """Retourne le chemin vers la base de données"""
        if os.environ.get("FLATPAK_ID"):
            data_root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
            data_dir = data_root / "BudgetApp"
        else:
            data_dir = Path.home() / ".BudgetApp"

        try:
            data_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise OSError(f"Impossible de créer le répertoire de données {data_dir}: {exc}") from exc
        return data_dir / "budget.db"
    
    # ===== PROPRIÉTÉS =====
    @property
    def salaire(self) -> float:
        """Salaire du mois actuel"""
        return self.mois_actuel.salaire if self.mois_actuel else 0.0
    
    @property
    def depenses(self) -> List[Depense]:
        """Liste des dépenses actuelles (lecture seule)"""
        return self._depenses.copy()
    
    # ===== GESTION DES MOIS =====
    def create_mois(self, nom: str, salaire_str: str = "0") -> Result:
        """Crée un nouveau mois avec validation complète"""
        try:
            validation_result = self._validator.validate_mois_data(nom, salaire_str)
            if not validation_result.is_valid:
                return Result.error("; ".join(validation_result.errors))
            
            mois_id = self._db_manager.create_mois(
                validation_result.validated_data['nom'],
                validation_result.validated_data['salaire']
            )
            
            self.mois_actuel = Mois(
                nom=validation_result.validated_data['nom'],
                salaire= 0,
                id=mois_id
            )
            self._depenses = []
            self._displayed_depenses = []  # ← AJOUT : Vider aussi la liste affichée
            self._current_search_term = ""  # ← AJOUT : Réinitialiser la recherche
            
            self._save_last_mois(self.mois_actuel.nom)
            self.notify_observers('mois_created', self.mois_actuel)
            return Result.success(f"Mois '{nom}' créé avec succès")
            
        except DatabaseError as e:
            logger.error(f"Erreur DB lors création mois: {e}")
            return Result.error(str(e))
        except Exception as e:
            logger.critical(f"Erreur inattendue lors création mois: {e}")
            return Result.error("Une erreur inattendue s'est produite")

    def create_mois_with_fixed_operations(self, nom: str) -> Result:
        """Crée un nouveau mois et y préremplit les opérations marquées comme 'est_fixe'.

        Comportement :
        - Si un mois est chargé en mémoire et contient des opérations marquées `est_fixe`,
          ce sont elles qui seront copiées dans le nouveau mois.
        - Sinon, on prend le mois le plus récent en base (s'il existe) et on copie ses
          opérations marquées `est_fixe`.
        - On copie également le salaire du mois source lorsque possible.
        """
        try:
            # Déterminer la source des opérations fixes
            source_salaire = 0.0
            fixed_operations = []

            if self.mois_actuel and any(getattr(d, 'est_fixe', False) for d in self._depenses):
                source_salaire = self.mois_actuel.salaire
                fixed_operations = [
                    Depense(
                        nom=d.nom,
                        montant=d.montant,
                        categorie=d.categorie,
                        date_depense=d.date_depense,
                        est_credit=d.est_credit,
                        effectue=d.effectue,
                        emprunte=d.emprunte,
                        est_fixe=True
                    ) for d in self._depenses if getattr(d, 'est_fixe', False)
                ]
            else:
                # Chercher le dernier mois existant en base
                mois_result = self._db_manager.get_all_mois()
                if mois_result:
                    last_mois = mois_result[0]
                    source_salaire = last_mois.salaire
                    deps = self._db_manager.get_depenses_by_mois(last_mois.id)
                    fixed_operations = [
                        Depense(
                            nom=d.nom,
                            montant=d.montant,
                            categorie=d.categorie,
                            date_depense=d.date_depense,
                            est_credit=d.est_credit,
                            effectue=d.effectue,
                            emprunte=d.emprunte,
                            est_fixe=True
                        ) for d in deps if getattr(d, 'est_fixe', False)
                    ]

            # Validation du nom et du salaire déterminé
            validation_result = self._validator.validate_mois_data(nom, str(source_salaire))
            if not validation_result.is_valid:
                return Result.error("; ".join(validation_result.errors))

            # Création transactionnelle du mois
            new_mois_id = self._db_manager.create_mois(validation_result.validated_data['nom'], validation_result.validated_data['salaire'])

            # Insérer les opérations fixes si présentes
            for dep in fixed_operations:
                try:
                    self._db_manager.create_depense(new_mois_id, dep)
                except Exception:
                    # Ne pas interrompre l'ensemble si une opération pose problème,
                    # on loggue et on continue.
                    logger.exception("Impossible d'insérer une opération fixe lors de la création du mois")

            # Charger le mois créé en mémoire pour l'affichage
            self.mois_actuel = Mois(nom=validation_result.validated_data['nom'], salaire=validation_result.validated_data['salaire'], id=new_mois_id)
            self._depenses = self._db_manager.get_depenses_by_mois(new_mois_id)
            self._displayed_depenses = self._depenses.copy()
            self._current_search_term = ""

            self._save_last_mois(self.mois_actuel.nom)
            self.notify_observers('mois_created', self.mois_actuel)
            return Result.success(f"Mois '{nom}' créé et prérempli avec {len(self._depenses)} opérations fixes")

        except DatabaseError as e:
            logger.error(f"Erreur DB lors création mois prérempli: {e}")
            return Result.error(str(e))
        except Exception as e:
            logger.critical(f"Erreur inattendue lors création mois prérempli: {e}")
            return Result.error("Une erreur inattendue s'est produite")
    
    def read_mois(self, nom: Optional[str] = None) -> Result:
        """Lit un mois sans modifier le modèle ni notifier l'interface.

        Sans nom, retrouve le mois de la dernière session.
        """
        try:
            if nom is None:
                nom = self._db_manager.get_config('last_mois')
                if not nom:
                    mois_list = self._db_manager.get_all_mois()
                    if not mois_list:
                        return Result.error("Aucun mois disponible. Créez un nouveau mois.")
                    nom = mois_list[0].nom
            mois = self._db_manager.get_mois_by_name(nom)
            if not mois:
                return Result.error(f"Mois '{nom}' non trouvé")
            depenses = self._db_manager.get_depenses_by_mois(mois.id)
            return Result.success(data=(mois, depenses))
        except Exception as e:
            logger.exception("Erreur lors de la lecture du mois")
            return Result.error(f"Erreur lors du chargement: {e}")

    def apply_loaded_mois(self, mois: Mois, depenses: List[Depense]) -> Result:
        """Applique les données chargées ; à appeler dans le thread graphique."""
        self.mois_actuel = mois
        self._depenses = depenses
        self._current_search_term = ""
        self._refresh_displayed_expenses()
        self._save_last_mois(mois.nom)
        self.notify_observers('mois_loaded', mois)
        return Result.success(f"Mois '{mois.nom}' chargé avec succès")

    def load_mois(self, nom: str) -> Result:
        """Version synchrone utilisée par les opérations internes du modèle."""
        result = self.read_mois(nom)
        if result.is_success:
            return self.apply_loaded_mois(*result.data)
        return result

    def delete_mois(self, nom: str) -> Result:
        """Supprime un mois et toutes ses dépenses"""
        try:
            deleted = self._db_manager.delete_mois(nom)
            if not deleted:
                return Result.error(f"Mois '{nom}' non trouvé")
            
            if self.mois_actuel and self.mois_actuel.nom == nom:
                self.clear_all_data()
                self.notify_observers('mois_cleared', None)
            
            self.notify_observers('mois_deleted', nom)
            return Result.success(f"Mois '{nom}' supprimé avec succès")
            
        except DatabaseError as e:
            logger.error(f"Erreur DB lors suppression mois: {e}")
            return Result.error(f"Erreur lors de la suppression: {e}")
        except Exception as e:
            logger.critical(f"Erreur inattendue lors suppression mois: {e}")
            return Result.error("Une erreur inattendue s'est produite")

    def duplicate_mois(self, new_name: str, reset_status: bool = False) -> Result:
        """
        Duplique le mois actuel avec un nouveau nom.
        
        Args:
            new_name: Le nom pour le mois dupliqué.
            reset_status: Si True, les statuts 'effectue' et 'emprunte' sont réinitialisés.
        """
        if not self.mois_actuel:
            return Result.error("Aucun mois chargé à dupliquer.")

        try:
            # 1. Validation du nouveau nom
            if not new_name or not new_name.strip():
                return Result.error("Le nom du nouveau mois ne peut pas être vide.")
            
            # On délègue la logique de bas niveau au DatabaseManager
            result = self._db_manager.duplicate_mois(self.mois_actuel.id, new_name.strip())
            
            # --- CORRECTION ---
            if result.is_success:
                # Si la duplication réussit, on charge ce nouveau mois pour l'afficher.
                # La méthode load_mois s'occupe déjà d'envoyer la bonne notification
                # à la vue pour qu'elle se mette à jour complètement.
                self.load_mois(new_name.strip())
            
            # 4. Notification (sans charger le mois ici)
            self.notify_observers('mois_duplicated', {'new_name': new_name})
            
            return Result.success(f"Mois '{self.mois_actuel.nom}' dupliqué vers '{new_name}'")

        except DatabaseError as e:
            logger.error(f"Erreur DB lors de la duplication: {e}")
            return Result.error(str(e))
        except Exception as e:
            logger.critical(f"Erreur inattendue lors de la duplication: {e}")
            return Result.error("Une erreur inattendue s'est produite.")

    def get_all_mois(self) -> Result:
        """Récupère tous les mois disponibles"""
        try:
            mois_list = self._db_manager.get_all_mois()
            return Result.success("Mois récupérés", data=mois_list)
        except DatabaseError as e:
            logger.error(f"Erreur DB lors récupération mois: {e}")
            return Result.error("Erreur lors de la récupération des mois")
        
    def rename_mois(self, new_name: str) -> Result:
        """Renomme le mois actuel."""
        if not self.mois_actuel:
            return Result.error("Aucun mois n'est chargé.")

        original_name = self.mois_actuel.nom
        if original_name == new_name.strip():
            return Result.success("Le nom est identique, aucune modification n'a été apportée.")

        try:
            validation_result = self._validator.validate_mois_data(new_name, str(self.mois_actuel.salaire))
            if "Le nom du mois est requis" in validation_result.errors:
                 return Result.error("Le nouveau nom ne peut pas être vide.")

            validated_new_name = validation_result.validated_data['nom']

            self._db_manager.update_mois_name(self.mois_actuel.id, validated_new_name)
            self.mois_actuel.nom = validated_new_name
            self._save_last_mois(validated_new_name)

            self.notify_observers('mois_renamed', {'new_name': validated_new_name})
            return Result.success(f"Mois '{original_name}' renommé en '{validated_new_name}'.")

        except DatabaseError as e:
            logger.error(f"Erreur DB lors du renommage: {e}")
            return Result.error(str(e))
        except Exception as e:
            logger.critical(f"Erreur inattendue lors du renommage: {e}")
            return Result.error("Une erreur inattendue est survenue.")

    
    # ===== GESTION DU SALAIRE =====
    def set_salaire(self, salaire_str: str) -> Result:
        """Met à jour le salaire du mois actuel"""
        if not self.mois_actuel:
            return Result.error("Aucun mois chargé")
        
        try:
            validation_result = self._validator.validate_mois_data(
                self.mois_actuel.nom, salaire_str
            )
            
            if not validation_result.is_valid:
                try:
                    salaire = float(salaire_str.replace(',', '.')) if salaire_str else 0.0
                    if salaire < 0:
                        return Result.error("Le salaire ne peut pas être négatif")
                except (ValueError, AttributeError):
                    return Result.error("Le salaire doit être un nombre valide")
            else:
                salaire = validation_result.validated_data['salaire']
            
            self.mois_actuel.salaire = salaire
            self._db_manager.update_mois_salaire(self.mois_actuel.id, salaire)
            
            self.notify_observers('salaire_updated', salaire)
            return Result.success("Salaire mis à jour")
            
        except DatabaseError as e:
            logger.error(f"Erreur DB lors mise à jour salaire: {e}")
            return Result.error("Erreur lors de la mise à jour du salaire")
        except Exception as e:
            logger.critical(f"Erreur inattendue lors mise à jour salaire: {e}")
            return Result.error("Une erreur inattendue s'est produite")
    
    # ===== GESTION DES DÉPENSES =====

    def add_expense(self, nom: str = "", montant_str: str = "0", 
               categorie: str = "Autres", effectue: bool = False, date_depense: str = datetime.now().strftime('%d/%m/%Y'),
               emprunte: bool = False, est_fixe: bool = False) -> Result:
        """
        MODIFICATION: Supprime l'appel redondant à _refresh_displayed_expenses.
        """
        if not self.mois_actuel:
            return Result.error("Aucun mois chargé")
        
        try:
             # Passe la date au validateur
            validation_result = self._validator.validate_expense_data(nom, montant_str, date_depense, categorie)
            if not validation_result.is_valid:
                logger.warning(f"Données de dépense partiellement invalides: {validation_result.errors}")
                return Result.error("; ".join(validation_result.errors)) # Ajoutez cette ligne pour montrer l'erreur à l'utilisateur

            depense = Depense(
                nom=validation_result.validated_data.get('nom', nom),
                montant=validation_result.validated_data.get('montant', 0.0),
                date_depense=validation_result.validated_data.get('date_depense'), 
                categorie=validation_result.validated_data.get('categorie', categorie),
                effectue=effectue,
                emprunte=emprunte,
                est_fixe=est_fixe
            )
            
            depense_id = self._db_manager.create_depense(self.mois_actuel.id, depense)
            depense.id = depense_id
            
            self._depenses.append(depense)
            # La vue ajoute toujours la nouvelle ligne pour permettre sa saisie.
            # La conserver aussi ici, même hors filtre, jusqu'au prochain
            # rafraîchissement : les actions utilisent les indices affichés.
            self._displayed_depenses.append(depense)
            
            # SUPPRESSION: Plus d'appel à _refresh_displayed_expenses
            self.notify_observers('expense_added', depense)
            
            return Result.success("Dépense ajoutée")
            
        except DatabaseError as e:
            logger.error(f"Erreur DB lors ajout dépense: {e}")
            return Result.error("Erreur lors de l'ajout de la dépense")
        except Exception as e:
            logger.critical(f"Erreur inattendue lors ajout dépense: {e}")
            return Result.error("Une erreur inattendue s'est produite")

    def update_expense(self, index: int, nom: str, montant_str: str, date_depense: str, 
                 categorie: str, effectue: bool, emprunte: bool, est_fixe: bool) -> Result:
        """
        MODIFICATION: Ne déclenche plus _refresh_displayed_expenses pour éviter 
        le rafraîchissement complet de la liste.
        """
        
        if not (0 <= index < len(self._displayed_depenses)):
            return Result.error("Index de dépense invalide.")
        
        depense_a_mettre_a_jour_id = self._displayed_depenses[index].id
        
        # Trouve la dépense correspondante dans la liste source
        original_depense = next((d for d in self._depenses if d.id == depense_a_mettre_a_jour_id), None)
        if not original_depense:
            return Result.error("Impossible de trouver la dépense originale à mettre à jour.")

        original_values = (
            original_depense.nom, original_depense.montant, original_depense.categorie,
            original_depense.date_depense, original_depense.effectue,
            original_depense.emprunte, original_depense.est_fixe, original_depense.est_credit,
        )
        displayed_depense = self._displayed_depenses[index]
        displayed_values = (
            displayed_depense.nom, displayed_depense.montant, displayed_depense.categorie,
            displayed_depense.date_depense, displayed_depense.effectue,
            displayed_depense.emprunte, displayed_depense.est_fixe, displayed_depense.est_credit,
        )

        validation = self._validator.validate_expense_data(nom, montant_str, date_depense, categorie)
        if not validation.is_valid:
            return Result.error("\n".join(validation.errors))
    
        # --- AJOUT : On garde en mémoire l'ancien statut de la bulle ---
        old_est_credit = original_depense.est_credit
        # Met à jour l'objet original
        original_depense.nom = validation.validated_data['nom']
        original_depense.montant = validation.validated_data['montant']
        original_depense.categorie = validation.validated_data['categorie']
        original_depense.date_depense = date_depense
        original_depense.effectue = effectue
        original_depense.emprunte = emprunte
        original_depense.est_fixe = est_fixe

        # --- AJOUT : Nouvelle logique pour piloter la bulle par la catégorie ---
        if original_depense.categorie == "Revenue":
            original_depense.est_credit = True
        # Si la catégorie N'EST PAS "Revenue"
        else:
            original_depense.est_credit = False
            

        try: 
            # MODIFICATION CRUCIALE: On met aussi à jour la liste affichée
            # pour que les deux listes restent synchronisées
            displayed_depense.nom = validation.validated_data['nom']
            displayed_depense.montant = validation.validated_data['montant']
            displayed_depense.categorie = validation.validated_data['categorie']
            displayed_depense.date_depense = date_depense
            displayed_depense.effectue = effectue
            displayed_depense.emprunte = emprunte
            displayed_depense.est_fixe = est_fixe
            displayed_depense.est_credit = original_depense.est_credit

            self._db_manager.update_depense(original_depense)

            # Toute modification d'une dépense doit déclencher une mise à jour
            # du récapitulatif, notamment lorsque le statut « Payé » change.
            self.notify_observers('expense_updated', {
                'index': index,
                'summary': self._calculate_summary_for_list(
                    self._displayed_depenses
                )
            })

            if original_depense.est_credit != old_est_credit:
                # On réutilise la notification existante, déjà gérée par la vue et le contrôleur
                self.notify_observers('expense_type_toggled', {
                    'index': index,
                    'est_credit': original_depense.est_credit
                })
           
            
            return Result.success()
        except DatabaseError as e:
            (original_depense.nom, original_depense.montant, original_depense.categorie,
             original_depense.date_depense, original_depense.effectue,
             original_depense.emprunte, original_depense.est_fixe, original_depense.est_credit) = original_values
            (displayed_depense.nom, displayed_depense.montant, displayed_depense.categorie,
             displayed_depense.date_depense, displayed_depense.effectue,
             displayed_depense.emprunte, displayed_depense.est_fixe, displayed_depense.est_credit) = displayed_values
            return Result.error(str(e))
            
    def remove_expense(self, index: int) -> Result:
        """Supprime une dépense"""
        if not (0 <= index < len(self._depenses)):
            return Result.error("Index de dépense invalide")
        
        try:
            depense = self._depenses[index]
            if depense.id:
                self._db_manager.delete_depense(depense.id)
            
            removed_depense = self._depenses.pop(index)
            
            self.notify_observers('expense_removed', {'index': index, 'depense': removed_depense})
            return Result.success("Dépense supprimée")
            
        except DatabaseError as e:
            logger.error(f"Erreur DB lors suppression dépense: {e}")
            return Result.error("Erreur lors de la suppression de la dépense")
        except Exception as e:
            logger.critical(f"Erreur inattendue lors suppression dépense: {e}")
            return Result.error("Une erreur inattendue s'est produite")
    
    # Dans model.py, remplacez la méthode sort_depenses

    def sort_depenses(self, sort_key: str, secondary_sort_key: Optional[str] = None) -> Result:
        """Met à jour les clés de tri et rafraîchit la liste."""
        self._current_sort_key = sort_key
        self._current_secondary_sort_key = secondary_sort_key
        self._refresh_displayed_expenses()
        return Result.success()
            
    def clear_all_expenses(self) -> Result:
        """Supprime toutes les dépenses du mois actuel"""
        if not self.mois_actuel:
            return Result.error("Aucun mois chargé")
        
        try:
            self._db_manager.delete_all_depenses_by_mois(self.mois_actuel.id)
            self._depenses.clear()
            
            self.notify_observers('all_expenses_cleared', None)
            return Result.success("Toutes les dépenses ont été supprimées")
            
        except DatabaseError as e:
            logger.error(f"Erreur DB lors suppression toutes dépenses: {e}")
            return Result.error("Erreur lors de la suppression des dépenses")
        except Exception as e:
            logger.critical(f"Erreur inattendue lors suppression toutes dépenses: {e}")
            return Result.error("Une erreur inattendue s'est produite")
    
    # ===== CALCULS FINANCIERS =====
    def get_total_depenses(self) -> float:
        """Retourne le total des dépenses (opérations de débit uniquement)."""
        # On ne somme que les montants où 'est_credit' est False
        return sum(d.montant for d in self._depenses if not d.est_credit)

    def get_total_depenses_effectuees(self) -> float:
        """Retourne le total des dépenses effectuées (débits uniquement)."""
        # On ajoute la condition 'not d.est_credit'
        return sum(d.montant for d in self._depenses if d.effectue and not d.est_credit)

    def get_total_depenses_non_effectuees(self) -> float:
        """Retourne le total des dépenses prévues (débits uniquement)."""
        total_depenses = self.get_total_depenses()
        total_effectue = self.get_total_depenses_effectuees()
        return total_depenses - total_effectue
    
    def get_total_emprunte(self) -> float:
        return sum(d.montant for d in self._depenses if d.emprunte)
    
    def get_argent_restant(self) -> float:
        """Calcule l'argent restant comme : total_revenus - total_dépenses"""
        return self.get_total_revenus() - self.get_total_depenses()


    def get_display_data(self) -> Optional[MoisDisplayData]:
        """Retourne un DTO avec toutes les données nécessaires pour l'affichage complet."""
        if not self.mois_actuel:
            return None
        
        total_depenses = self.get_total_depenses()
        total_effectue = self.get_total_depenses_effectuees()
        total_revenus = self.get_total_revenus()
        total_depenses_fixes = self.get_total_depenses_fixes()
        reste_apres_fixes = total_revenus - total_depenses_fixes
        count_depenses = sum(1 for d in self._depenses if not d.est_credit)
        count_revenus = sum(1 for d in self._depenses if d.est_credit)
        
        return MoisDisplayData(
            nom=self.mois_actuel.nom,
            salaire=self.salaire,
            nombre_depenses=len(self._depenses), # <-- Ajout ici
            depenses=self._displayed_depenses, 
            total_depenses=total_depenses,
            argent_restant=total_revenus - total_depenses,
            total_effectue=total_effectue,
            total_non_effectue=total_depenses - total_effectue,
            total_emprunte=self.get_total_emprunte(),
            total_revenus=self.get_total_revenus(),
            total_depenses_fixes=total_depenses_fixes,
            count_depenses=count_depenses,
            count_revenus=count_revenus,
            reste_apres_fixes=reste_apres_fixes
        )
    
    def get_summary_data(self) -> Dict[str, float]:
        """
        Retourne un dictionnaire avec toutes les données agrégées
        pour le récapitulatif.
        """
        return {
            "nombre_depenses": self.get_nombre_depenses(),
            "total_depenses": self.get_total_depenses(),
            "argent_restant": self.get_argent_restant(),
            "total_effectue": self.get_total_depenses_effectuees(),
            "total_non_effectue": self.get_total_depenses_non_effectuees(),
            "total_emprunte": self.get_total_emprunte(),
            "total_revenus": self.get_total_revenus(),
            "total_depenses_fixes": self.get_total_depenses_fixes()
        }
    
    def get_graph_data(self) -> Tuple[List[str], List[float], float, Dict[str, float], List[Dict], Dict[str, float]]:
        """
        Prépare les données pour les graphiques en excluant les crédits (revenus)
        et en tronquant les libellés trop longs.
        """
        valid_expenses = [
            d for d in self._depenses 
            if d.montant > 0 and d.nom.strip() and not d.est_credit
        ]
        
        if not valid_expenses:
            return [], [], 0.0, {}, [], {}
        
        # --- MODIFICATION 1 : Tronquer les noms de dépenses pour le graphique en barres ---
        labels = [
            (d.nom[:21] + '...') if len(d.nom) > 21 else d.nom 
            for d in valid_expenses
        ]

        values = [d.montant for d in valid_expenses]
        argent_restant = self.get_argent_restant()
        
        categories_data = {}
        first_word_data = {}
        for d in valid_expenses:
            categorie_label = (d.categorie[:21] + '...') if len(d.categorie) > 21 else d.categorie
            categories_data[categorie_label] = categories_data.get(categorie_label, 0) + d.montant

            first_word = d.nom.strip().split()[0] if d.nom.strip().split() else "Autres"
            first_word = re.sub(r"^[^\wÀ-ÿ]*(.*?)[^\wÀ-ÿ]*$", r"\1", first_word)
            if not first_word:
                first_word = "Autres"
            first_word_data[first_word] = first_word_data.get(first_word, 0) + d.montant
        
        monthly_trends = self.get_monthly_trends_data()

        return labels, values, argent_restant, categories_data, monthly_trends, first_word_data
    
    def get_monthly_trends_data(self) -> List[Dict]:
        """Récupère les données de revenus et de dépenses pour tous les mois."""
        try:
            return self._db_manager.get_all_monthly_summary()
        except DatabaseError as e:
            logger.error(f"Erreur DB lors de la récupération des tendances mensuelles: {e}")
            return []
        
    # ===== IMPORT/EXPORT =====
    def export_to_json(self, filepath: Path) -> Result:
        """Orchestre l'export du mois actuel vers un fichier JSON."""
        if not self.mois_actuel:
            return Result.error("Aucun mois n'est chargé pour l'export.")
        
        # S'assure qu'un nom de fichier a une extension .json
        if not filepath.name.endswith('.json'):
            filepath = filepath.with_suffix('.json')
            
        return self._import_export_service.export_to_json(self.mois_actuel.id, filepath)

    def export_month_report_pdf(self, filepath: Path) -> Result:
        """Génère un rapport PDF complet du mois courant."""
        if not self.mois_actuel:
            return Result.error("Aucun mois n'est chargé pour le rapport PDF.")

        if filepath.suffix.lower() != '.pdf':
            filepath = filepath.with_suffix('.pdf')

        return self._import_export_service.export_month_report_pdf(self.mois_actuel.id, filepath)

    def export_month_report_pdf_sorted_by_amount(self, filepath: Path) -> Result:
        """Génère un rapport PDF complet du mois courant trié par montant décroissant."""
        if not self.mois_actuel:
            return Result.error("Aucun mois n'est chargé pour le rapport PDF.")

        if filepath.suffix.lower() != '.pdf':
            filepath = filepath.with_suffix('.pdf')

        return self._import_export_service.export_month_report_pdf_sorted_by_amount(self.mois_actuel.id, filepath)

    def import_from_json(self, filepath: Path, new_mois_name: str) -> Result:
        """Orchestre l'import d'un fichier JSON comme un nouveau mois."""
        if not new_mois_name or not new_mois_name.strip():
            return Result.error("Le nom du nouveau mois ne peut pas être vide.")

        result = self._import_export_service.import_from_json(filepath, new_mois_name.strip())
        
        # --- CORRECTION ---
        if result.is_success:
            # Si l'import réussit, on charge ce nouveau mois pour l'afficher.
            # La méthode load_mois s'occupe déjà d'envoyer la bonne notification
            # à la vue pour qu'elle se mette à jour complètement.
            self.load_mois(new_mois_name.strip())
        
        return result
        
    # ===== MÉTHODES DE SESSION =====
    def load_data_from_last_session(self) -> Result:
        try:
            last_mois = self._db_manager.get_config('last_mois')
            if last_mois:
                return self.load_mois(last_mois)
            else:
                result = self.get_all_mois()
                if result.is_success and result.data:
                    return self.load_mois(result.data[0].nom)
                else:
                    return Result.error("Aucun mois disponible. Créez un nouveau mois.")
        except Exception as e:
            logger.error(f"Erreur lors du chargement de la dernière session: {e}")
            return Result.error("Erreur lors du chargement de la session précédente")
    
    def clear_all_data(self):
        self.mois_actuel = None
        self._depenses.clear()
        logger.info("Données locales réinitialisées")
    
    # ===== MÉTHODES PRIVÉES =====
    def _save_last_mois(self, nom_mois: str):
        try:
            self._db_manager.save_config('last_mois', nom_mois)
        except Exception as e:
            logger.warning(f"Impossible de sauvegarder le dernier mois: {e}")
    
    def _reload_current_mois_data(self):
        if self.mois_actuel:
            try:
                mois = self._db_manager.get_mois_by_name(self.mois_actuel.nom)
                if mois:
                    self.mois_actuel = mois
                
                self._depenses = self._db_manager.get_depenses_by_mois(self.mois_actuel.id)
                logger.info(f"Données du mois '{self.mois_actuel.nom}' rechargées")
            except Exception as e:
                logger.error(f"Erreur lors du rechargement des données: {e}")
    
    # ===== MÉTHODES DE DEBUG =====
    def get_model_state(self) -> Dict[str, Any]:
        return {
            'mois_actuel': self.mois_actuel,
            'nombre_depenses': len(self._depenses),
            'total_depenses': self.get_total_depenses(),
            'argent_restant': self.get_argent_restant()
        }

    # Dans model.py, remplacez la méthode import_from_excel

    def import_from_excel(self, filepath: Path, new_mois_name: str, progress_callback=None) -> Result:
        """
        Gère l'importation d'un fichier Excel 
        """
        try:
            if not new_mois_name or not new_mois_name.strip():
                return Result.error("Le nom du nouveau mois ne peut pas être vide.")

            result = self._import_export_service.import_from_excel(filepath, new_mois_name.strip())   
            return result    

        except Exception as e:
            logger.critical(f"Erreur inattendue lors de l'import Excel: {e}")
            return Result.error("Une erreur inattendue s'est produite lors de l'import.")
                      
    # AJOUT : Méthodes pour gérer le thème
    def save_theme_preference(self, theme: str):
        """Sauvegarde le thème préféré ('light' or 'dark') dans la config."""
        try:
            self._db_manager.save_config('theme', theme)
            # On notifie les observateurs que le thème a changé
            self.notify_observers('theme_changed', theme)
        except Exception as e:
            logger.warning(f"Impossible de sauvegarder la préférence de thème : {e}")

    def get_theme_preference(self) -> str:
        """Récupère le thème préféré depuis la config, défaut sur 'light'."""
        try:
            theme = self._db_manager.get_config('theme')
            return theme if theme in ['light', 'dark'] else 'light'
        except Exception as e:
            logger.warning(f"Impossible de récupérer la préférence de thème : {e}")
            return 'light'
        
    # --- AJOUT : Nouvelle méthode pour basculer le type de l'opération ---
    def toggle_expense_credit_status(self, index: int) -> Result:
        """Inverse le statut 'est_credit' d'une dépense et le sauvegarde."""
        if not (0 <= index < len(self._displayed_depenses)):
            return Result.error("Index de dépense invalide.")

        # On récupère l'objet depuis la liste affichée pour trouver son ID
        depense_to_toggle = self._displayed_depenses[index]
        
        # On trouve le même objet dans la liste source (_depenses) grâce à l'ID
        original_depense = next((d for d in self._depenses if d.id == depense_to_toggle.id), None)
        if not original_depense:
            return Result.error("Impossible de trouver la dépense originale à mettre à jour.")

        # On inverse la valeur booléenne
        new_status = not original_depense.est_credit
        old_original_category = original_depense.categorie
        old_displayed_category = depense_to_toggle.categorie
        original_depense.est_credit = new_status
        depense_to_toggle.est_credit = new_status # On s'assure que les deux listes sont synchronisées

        if new_status is True:  # Si l'opération devient un revenu
            original_depense.categorie = "Revenue"
            depense_to_toggle.categorie = "Revenue"
        # Si l'opération redevient une dépense ET que sa catégorie était "Revenue"
        elif new_status is False and original_depense.categorie == "Revenue":
            original_depense.categorie = "Autres"  # On la remet par défaut
            depense_to_toggle.categorie = "Autres"

        try:
            # On réutilise la méthode de mise à jour existante qui sauvegarde l'objet entier
            self._db_manager.update_depense(original_depense)
            
            # On notifie la vue pour qu'elle change juste l'émoji, sans tout redessiner
            self.notify_observers('expense_type_toggled', {
                'index': index, 
                'est_credit': new_status,
                'categorie': original_depense.categorie  # Nouvelle information
            })
            
            return Result.success()
        except DatabaseError as e:
            # En cas d'erreur de la base de données, on annule le changement en mémoire
            original_depense.est_credit = not new_status
            depense_to_toggle.est_credit = not new_status
            original_depense.categorie = old_original_category
            depense_to_toggle.categorie = old_displayed_category
            return Result.error(str(e))
