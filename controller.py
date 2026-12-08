# controller.py (Version finale refactorisée)

import logging
from datetime import datetime
from core.data_models import Depense
from PyQt6.QtCore import QObject, QThread, QTimer, Qt, pyqtSlot
from PyQt6.QtWidgets import QApplication

# --- IMPORTS DEPUIS LA NOUVELLE STRUCTURE ---
from core.data_models import Result
from graph_view import GraphDialog
from workers.task_workers import BitcoinPriceWorker, ExcelImportWorker, MonthLoadWorker

logger = logging.getLogger(__name__)

class BudgetController(QObject):
    """
    Contrôleur de l'application Budget.
    Orchestre les interactions entre le modèle et la vue.
    """
    def handle_budget_planning(self):
        if not self.model.mois_actuel:
            self.view.show_info_message('Sélectionnez un mois pour définir vos objectifs.')
            return
        from ui.budget_planning import BudgetPlanningDialog
        try:
            dialog = BudgetPlanningDialog(
                self.model.mois_actuel.nom, self.model.get_planning_expenses(),
                self.model.categories, self.model.get_budget_plan(),
                self.model.save_budget_plan, self.view)
            dialog.exec()
        except Exception as exc:
            self.view.show_error_message(str(exc))

    def __init__(self, model):
        super().__init__()
        self.model = model
        self.view = None
        self.model.add_observer(self)

        # AJOUT: Variables pour éviter les rafraîchissements multiples
        self._update_timer = None
        self._pending_live_update = False

        self.import_thread = None
        self.import_worker = None
        self.btc_thread = None
        self.btc_worker = None
        self.load_thread = None
        self.load_worker = None
        self._load_request_id = 0
        self._pending_month_load = None
        self._closing = False
        app = QApplication.instance()
        if app:
            app.aboutToQuit.connect(self._shutdown_month_loading)

        # --- AJOUT : Timer pour la recherche différée ---
        self.search_timer = QTimer()
        self.search_timer.setSingleShot(True)
        # On met une temporisation de 400ms. Ajustez si besoin.
        self.search_timer.setInterval(400) 
        self.search_timer.timeout.connect(self._perform_search)

        # --- AJOUT : Timer pour forcer les mises à jour GUI pendant le chargement ---
        self._gui_update_timer = QTimer()
        self._gui_update_timer.setSingleShot(False)
        self._gui_update_timer.setInterval(50)  # Toutes les 50ms
        self._gui_update_timer.timeout.connect(self._process_gui_events)

    def set_view(self, view):
        """Associe la vue à ce contrôleur."""
        self.view = view
        # AJOUT: Timer pour les mises à jour différées
        self._update_timer = QTimer()
        self._update_timer.setSingleShot(True)
        self._update_timer.timeout.connect(self._perform_live_update)

        if hasattr(self.view, 'btn_refresh_btc'):
            self.view.btn_refresh_btc.clicked.connect(self.handle_fetch_bitcoin_price)

    def start_application(self):
        """Démarre l'application."""
        self.model.initialize_backend()
        theme = self.model.get_theme_preference()
        if self.view:
            self.view.apply_theme(theme)
            self.view.clear_for_loading("Chargement des données...")
        self._refresh_mois_list()
        self._load_mois_async(None)
        self.handle_fetch_bitcoin_price()

    # --- GESTIONNAIRES D'ÉVÉNEMENTS (HANDLERS) ---

    def handle_fetch_bitcoin_price(self):
        """Gère la récupération du prix du BTC en utilisant un QThread."""
        self.view.update_bitcoin_price("Chargement...", "Récupération en cours...")
        self.view.btn_refresh_btc.setEnabled(False)

        self.btc_thread = QThread()
        self.btc_worker = BitcoinPriceWorker(self.model)
        self.btc_worker.moveToThread(self.btc_thread)
        
        self.btc_thread.started.connect(self.btc_worker.run)
        self.btc_worker.finished.connect(self._on_bitcoin_price_fetched)
        
        self.btc_worker.finished.connect(self.btc_thread.quit)
        self.btc_worker.finished.connect(self.btc_worker.deleteLater)
        self.btc_thread.finished.connect(self.btc_thread.deleteLater)

        self.btc_thread.start()

    def handle_import_from_excel(self):
        """Gère l'import depuis un fichier Excel en utilisant un QThread."""
        filepath = self.view.get_excel_import_filepath()
        if not filepath:
            return

        default_name = f"Import {filepath.stem} {datetime.now().strftime('%B %Y')}"
        new_name = self.view.ask_for_string("Nouveau mois", "Entrez le nom pour ce nouveau mois importé :", default_name)
        if not new_name:
            return

        self.view.set_month_actions_enabled(False)
        self.view.update_status_bar(f"Importation de '{filepath.name}' en cours...", duration=0)
        self.view.show_progress_bar(indeterminate=True)
        self._gui_update_timer.start()  # Démarre le timer pour animer la barre
        QApplication.processEvents()
        
        self.import_thread = QThread()
        self.import_worker = ExcelImportWorker(self.model, filepath, new_name)
        self.import_worker.moveToThread(self.import_thread)
        
        self.import_thread.started.connect(self.import_worker.run)
        self.import_worker.finished.connect(self._on_import_excel_finished)
        
        self.import_worker.finished.connect(self.import_thread.quit)
        self.import_worker.finished.connect(self.import_worker.deleteLater)
        self.import_thread.finished.connect(self.import_thread.deleteLater)

        QTimer.singleShot(100, self.import_thread.start)

    def handle_import_from_alsace_excel(self):
        """Gère l'import d'un fichier Excel format Alsace."""
        filepath = self.view.get_excel_import_filepath()
        if not filepath:
            return

        default_name = f"Alsace {filepath.stem} {datetime.now().strftime('%B %Y')}"
        new_name = self.view.ask_for_string("Nouveau mois Alsace", "Nom du mois :", default_name)
        if not new_name:
            return

        self.view.set_month_actions_enabled(False)
        self.view.update_status_bar(f"Importation Alsace '{filepath.name}'...", duration=0)
        self.view.show_progress_bar(indeterminate=True)
        self._gui_update_timer.start()  # Démarre le timer pour animer la barre
        QApplication.processEvents()

        from workers.task_workers import AlsaceExcelImportWorker
        self.import_thread = QThread()
        self.import_worker = AlsaceExcelImportWorker(self.model, filepath, new_name)
        self.import_worker.moveToThread(self.import_thread)

        self.import_thread.started.connect(self.import_worker.run)
        self.import_worker.finished.connect(self._on_import_excel_finished)

        self.import_worker.finished.connect(self.import_thread.quit)
        self.import_worker.finished.connect(self.import_worker.deleteLater)
        self.import_thread.finished.connect(self.import_thread.deleteLater)

        QTimer.singleShot(100, self.import_thread.start)

    
    def handle_create_mois(self):
        """Gère la création d'un nouveau mois."""
        try:
            mois_data = self.view.get_new_mois_input()
            if mois_data:
                # Proposer le choix à l'utilisateur : créer avec ou sans opérations fixes
                prompt = (
                    "Voulez-vous préremplir ce nouveau mois avec les opérations marquées comme 'Fixe' \n"
                    "depuis le mois actuellement chargé (ou depuis le dernier mois existant) ?"
                )
                use_fixed = self.view.ask_confirmation("Créer avec opérations fixes", prompt)

                if use_fixed:
                    result = self.model.create_mois_with_fixed_operations(mois_data['nom'])
                else:
                    result = self.model.create_mois(mois_data['nom'])

                self._handle_result(result)
        except Exception as e:
            logger.error(f"Erreur lors de la création du mois: {e}")
            self.view.show_error_message(f"Une erreur inattendue est survenue: {e}")

    def handle_load_mois_from_combo(self, index: int):
        """Gère le chargement d'un mois depuis la sélection dans le ComboBox."""
        if index >= 0:
            nom_mois = self.view.mois_selector_combo.itemText(index)
            if nom_mois and (not self.model.mois_actuel or self.model.mois_actuel.nom != nom_mois):
                self._load_mois_async(nom_mois)

    def handle_delete_mois(self):
        """Gère la suppression du mois actuel."""
        if not self.model.mois_actuel:
            self.view.show_warning_message("Aucun mois n'est chargé pour être supprimé.")
            return

        nom_mois = self.model.mois_actuel.nom
        if self.view.ask_confirmation("Confirmation de suppression", f"Êtes-vous sûr de vouloir supprimer '{nom_mois}' et toutes ses dépenses ?"):
            result = self.model.delete_mois(nom_mois)
            self._handle_result(result)

    def handle_rename_mois(self):
        """Gère le renommage du mois actuel."""
        if not self.model.mois_actuel:
            self.view.show_warning_message("Veuillez charger un mois pour le renommer.")
            return

        original_name = self.model.mois_actuel.nom
        new_name = self.view.ask_for_string("Renommer le mois", "Entrez le nouveau nom du mois :", original_name)
        if new_name and new_name.strip() != original_name:
            result = self.model.rename_mois(new_name)
            self._handle_result(result)

    def handle_duplicate_mois(self):
        """Gère la duplication du mois actuel."""
        if not self.model.mois_actuel:
            self.view.show_warning_message("Veuillez charger un mois à dupliquer.")
            return

        original_name = self.model.mois_actuel.nom
        default_new_name = f"Copie de {original_name}"
        new_name = self.view.ask_for_string("Dupliquer le mois", "Entrez le nom du nouveau mois :", default_new_name)
        
        if new_name:
            try:
                self.view.set_month_actions_enabled(False)
                self.view.show_progress_bar(indeterminate=True)
                self.view.update_status_bar(f"Duplication vers '{new_name}' en cours...", duration=0)
                QApplication.processEvents()

                result = self.model.duplicate_mois(new_name)
                self._handle_result(result)
            finally:
                self.view.hide_progress_bar()
                self.view.set_month_actions_enabled(True)

    def handle_add_expense(self):
        """Gère l'ajout d'une nouvelle dépense."""
        if self.model.mois_actuel:
            result = self.model.add_expense()
            self._handle_result(result, show_success=False)
        else:
            self.view.show_warning_message("Veuillez d'abord créer ou charger un mois.")

    # controller.py

    def handle_update_expense(self, index: int):
        """Gère la mise à jour d'une dépense."""
        try:
            data = self.view.get_expense_data(index)
            if data:
                # On retire la clé 'est_credit' qui est utile pour le calcul en direct
                # mais ne doit pas être passée à la méthode de mise à jour du modèle,
                # car cette propriété n'est pas modifiable depuis l'interface.
                data.pop('est_credit', None)
                
                result = self.model.update_expense(index, **data)
                self._handle_result(result, show_success=False)

        except Exception as e:
            logger.error(f"Erreur critique lors de la mise à jour de la dépense {index}: {e}")
            self.view.show_error_message(f"Impossible de sauvegarder la dépense : {e}")

    def handle_remove_expense_by_id(self, depense_id: int):
        """Gère la suppression d'une dépense via son ID."""
        if self.view.ask_confirmation("Confirmation", "Supprimer cette dépense ?"):
            result = self.model.remove_expense_by_id(depense_id)
            self._handle_result(result)

    def handle_remove_expenses_by_ids(self, depense_ids: list):
        """Gère la suppression de plusieurs dépenses par leurs IDs, avec une seule confirmation."""
        if not depense_ids:
            return

        if not self.view.ask_confirmation("Confirmation", f"Supprimer {len(depense_ids)} dépense(s) sélectionnée(s) ?"):
            return

        for dep_id in depense_ids:
            try:
                result = self.model.remove_expense_by_id(dep_id)
                self._handle_result(result, show_success=False)
            except Exception as e:
                logger.exception(f"Erreur lors de la suppression de l'opération {dep_id}: {e}")

    def handle_sort_expenses(self):
        """Gère le tri des dépenses en fonction de l'option choisie dans la vue."""
        if not self.model.mois_actuel:
            return
        try:
            self.view.set_month_actions_enabled(False)
            self.view.show_progress_bar(indeterminate=True)
            self.view.update_status_bar("Tri des dépenses en cours...", duration=0)
            QApplication.processEvents()
            sort_key = self.view.get_sort_key()
            secondary_sort_key = getattr(
                self.view, 'get_secondary_sort_key', lambda: None
            )()
            result = self.model.sort_depenses(sort_key, secondary_sort_key)
            self._handle_result(result, show_success=False)
        finally:
            self.view.hide_progress_bar()
            self.view.set_month_actions_enabled(True)
            if not self.view.is_rendering_expenses:
                self.view.update_status_bar("Tri terminé.", duration=3000)
            
    def handle_export_to_json(self):
        """Gère l'export vers JSON"""
        if not self.model.mois_actuel:
            self.view.show_warning_message("Veuillez d'abord créer ou charger un mois.")
            return
        filepath = self.view.get_export_filepath()
        if not filepath:
            return
        result = self.model.export_to_json(filepath)
        self._handle_result(result)

    def handle_generate_month_report_pdf(self):
        """Génère un rapport PDF complet du mois courant."""
        if not self.model.mois_actuel:
            self.view.show_warning_message("Veuillez d'abord créer ou charger un mois.")
            return

        filepath = self.view.get_pdf_report_filepath()
        if not filepath:
            return

        self.view.set_month_actions_enabled(False)
        self.view.show_progress_bar(indeterminate=True)
        self.view.update_status_bar("Génération du rapport PDF en cours...", duration=0)
        QApplication.processEvents()

        try:
            result = self.model.export_month_report_pdf(filepath)
            self._handle_result(result)
        finally:
            self.view.hide_progress_bar()
            self.view.set_month_actions_enabled(True)

    def handle_generate_month_report_pdf_sorted_by_amount(self):
        """Génère un rapport PDF trié par montant décroissant."""
        if not self.model.mois_actuel:
            self.view.show_warning_message("Veuillez d'abord créer ou charger un mois.")
            return

        filepath = self.view.get_pdf_report_filepath()
        if not filepath:
            return

        self.view.set_month_actions_enabled(False)
        self.view.show_progress_bar(indeterminate=True)
        self.view.update_status_bar("Génération du rapport PDF (trié par montant) en cours...", duration=0)
        QApplication.processEvents()

        try:
            result = self.model.export_month_report_pdf_sorted_by_amount(filepath)
            self._handle_result(result)
        finally:
            self.view.hide_progress_bar()
            self.view.set_month_actions_enabled(True)

    def handle_import_from_json(self):
        """Gère l'import depuis JSON en créant un nouveau mois."""
        filepath = self.view.get_import_filepath()
        if not filepath:
            return
        default_name = f"Import {filepath.stem} {datetime.now().strftime('%B %Y')}"
        new_name = self.view.ask_for_string("Importer un nouveau mois", "Entrez le nom pour ce nouveau mois importé :", default_name)
        if not new_name:
            return
        try:
            self.view.set_month_actions_enabled(False)
            self.view.show_progress_bar(indeterminate=True)
            self.view.update_status_bar(f"Importation de '{filepath.name}'...", duration=0)
            QApplication.processEvents()
            result = self.model.import_from_json(filepath, new_name)
            self._handle_result(result)
        finally:
            self.view.hide_progress_bar()
            self.view.set_month_actions_enabled(True)

    def handle_live_update(self):
        """
        MODIFICATION: Planifie une mise à jour différée au lieu d'une mise à jour immédiate
        pour éviter les rafraîchissements multiples.
        """
        self._schedule_live_update()

    def _schedule_live_update(self):
        """
        NOUVEAU: Planifie une mise à jour live avec un délai pour éviter les appels multiples.
        """
        if self._update_timer and not self._pending_live_update:
            self._pending_live_update = True
            self._update_timer.start(50)  # Délai de 50ms

    def _perform_live_update(self):
        """
        NOUVEAU: Effectue la vraie mise à jour live des totaux.
        """
        self._pending_live_update = False
        
        if not self.view or not self.model.mois_actuel:
            return

        if self.view.is_rendering_expenses:
            return

        try:
            # Créer une liste temporaire des dépenses avec les valeurs actuelles de l'interface
            temp_expenses = []
            
            for i in range(len(self.view.expense_rows)):
                data = self.view.get_expense_data(i)
                if not data: 
                    continue

                # Récupérer le montant depuis l'interface
                montant_str = data.get('montant_str', '0').replace(',', '.')
                try:
                    montant = float(montant_str) if montant_str.strip() and montant_str.strip() != '-' else 0.0
                except (ValueError, TypeError):
                    montant = 0.0

                # Créer un objet temporaire avec les valeurs de l'interface
                temp_expense = type('TempExpense', (), {
                    'montant': montant,
                    'est_credit': data.get('est_credit', False),
                    'effectue': data.get('effectue', False),
                    'emprunte': data.get('emprunte', False),
                    'est_fixe': data.get('est_fixe', False)
                })()
                
                temp_expenses.append(temp_expense)

            # Utiliser la méthode du modèle pour calculer les totaux
            summary_data = self.model._calculate_summary_for_list(temp_expenses)
            
            # Mettre à jour SEULEMENT le récapitulatif, pas la liste des dépenses
            self.view.update_summary_display(summary_data)

        except Exception as e:
            logger.error(f"Erreur dans _perform_live_update: {e}")

    def handle_toggle_theme(self):
        """Bascule entre le thème clair et le thème sombre."""
        current_theme = self.model.get_theme_preference()
        new_theme = 'dark' if current_theme == 'light' else 'light'
        self.model.save_theme_preference(new_theme)

    def handle_show_graphs(self):
        """Ouvre une fenêtre affichant les graphiques pour le mois en cours."""
        if not self.model.mois_actuel:
            self.view.show_warning_message("Veuillez charger un mois pour voir les graphiques.")
            return
        graph_data = self.model.get_graph_data()
        if not graph_data or (not graph_data[2] and not graph_data[3]):
            self.view.show_info_message("Aucune dépense ou revenu à afficher dans les graphiques.")
            return
        dialog = GraphDialog(graph_data, self.view)
        dialog.exec()

    # --- SLOTS (RÉPONSES AUX WORKERS) ---
    
    def _on_bitcoin_price_fetched(self, result: Result):
        """Slot qui gère le résultat une fois la récupération du prix terminée."""
        if result.is_success:
            price = result.data
            price_str = f"{price:,.2f} €".replace(",", " ")
            tooltip = f"Dernière mise à jour le {datetime.now().strftime('%d/%m/%Y à %H:%M:%S')}"
            if result.message:
                tooltip += f"\n{result.message}"
            self.view.update_bitcoin_price(price_str, tooltip)
        else:
            self.view.update_bitcoin_price("Erreur", result.error)
        self.view.btn_refresh_btc.setEnabled(True)

    def _on_import_excel_finished(self, result: Result):
        """Slot qui gère le résultat une fois l'import en arrière-plan terminé."""
        self._gui_update_timer.stop()  # Arrête le timer d'animation
        self._handle_result(result)
        if result.is_success and self.import_worker:
            new_name = self.import_worker.new_name
            self._load_mois_async(new_name)
        else:
            self.view.hide_progress_bar()
            self.view.set_month_actions_enabled(True)
            self.view.update_status_bar("L'importation a échoué.", duration=5000)

    # --- MÉTHODE DE L'OBSERVATEUR ---

    def on_model_changed(self, event_type: str, data: any):
        """
        MODIFICATION: Optimisation pour éviter les rafraîchissements redondants.
        """
        if not self.view: 
            return
        
        logger.info(f"Événement reçu: {event_type}")

        if event_type == 'display_updated':
            # Cet événement gère tous les rafraîchissements de la liste et du résumé
            self.view.refresh_expense_list(data['expenses'])
            self.view.update_summary_display(data['summary'])
            
        elif event_type == 'expense_type_toggled':
            # Transmet aussi la catégorie pour garder la ligne synchronisée avec le modèle.
            self.view.update_expense_row_display(data['index'], data)

        elif event_type == 'expense_updated':
            # Le modèle vient de sauvegarder une dépense : le résumé fourni
            # contient déjà le nouvel état de la checkbox « Payé ».
            self.view.update_summary_display(data['summary'])

        elif event_type == 'theme_changed':
            self.view.apply_theme(data)
            
        elif event_type == 'mois_created':
            # Pour un nouveau mois, on force le nettoyage de la liste des dépenses
            # avant de rafraîchir l'affichage complet.
            self.view.clear_all_expenses()
            self._refresh_complete_view()
            self._refresh_mois_list()
            
        elif event_type == 'mois_loaded':
            # La liste et les totaux ont déjà été actualisés par display_updated.
            self._refresh_mois_list()
            self.view.scroll_expenses_to_top()
            
        elif event_type in ['mois_deleted', 'mois_duplicated', 'mois_renamed']:
            self._refresh_mois_list(select_first=True)
            
        elif event_type == 'salaire_updated':
            self.view.update_salary_display(data)
            # MODIFICATION: Utilise la mise à jour différée
            self._schedule_live_update()
            
        elif event_type == 'expense_added':
            self.view.add_expense_widget(data, len(self.view.expense_rows))
            self.view.scroll_expenses_to_bottom()
            self.view.focus_on_last_expense_name()
            # MODIFICATION: Utilise la mise à jour différée
            self._schedule_live_update()
            
        elif event_type == 'expense_removed':
            self.view.remove_expense_widget(data['index'])
            # MODIFICATION: Utilise la mise à jour différée
            self._schedule_live_update()

    # --- MÉTHODES PRIVÉES ---

    def _load_mois_async(self, nom_mois):
        """Lit les données dans un worker ; seule la dernière demande est appliquée."""
        if self._closing:
            return
        self._load_request_id += 1
        self._pending_month_load = (self._load_request_id, nom_mois)
        self.search_timer.stop()
        if self._update_timer:
            self._update_timer.stop()
            self._pending_live_update = False
        self.view.set_month_actions_enabled(False)
        self.view.clear_for_loading(
            f"Chargement de '{nom_mois}'..." if nom_mois else "Chargement des données..."
        )
        self.view.show_progress_bar(indeterminate=True)
        if self.load_thread is None:
            self._start_pending_month_load()

    def _start_pending_month_load(self):
        request_id, name = self._pending_month_load
        self._pending_month_load = None
        self.load_thread = QThread(self)
        self.load_worker = MonthLoadWorker(self.model, name, request_id)
        self.load_worker.moveToThread(self.load_thread)
        self.load_thread.started.connect(self.load_worker.run)
        self.load_worker.finished.connect(self._on_month_loaded, Qt.ConnectionType.QueuedConnection)
        self.load_worker.finished.connect(self.load_worker.deleteLater)
        # quit doit fonctionner même pendant l'attente à la fermeture.
        self.load_worker.finished.connect(self.load_thread.quit, Qt.ConnectionType.DirectConnection)
        self.load_thread.finished.connect(self._on_month_thread_finished)
        self.load_thread.finished.connect(self.load_thread.deleteLater)
        self.load_thread.start()

    @pyqtSlot(int, Result)
    def _on_month_loaded(self, request_id, result):
        if self._closing or request_id != self._load_request_id:
            return
        try:
            if result.is_success:
                result = self.model.apply_loaded_mois(*result.data)
            else:
                # clear_for_loading() a vidé l'écran. Ne pas réafficher les
                # données du mois précédent sous le nom du mois demandé.
                self.view.update_status_bar(
                    f"Échec du chargement : {result.error}", is_error=True
                )
            self._handle_result(result, show_success=False)
        except Exception as e:
            logger.exception("Erreur lors de l'affichage du mois chargé")
            self._handle_result(Result.error(f"Impossible d'afficher le mois : {e}"))
        finally:
            self.view.hide_progress_bar()
            self.view.set_month_actions_enabled(True)

    @pyqtSlot()
    def _on_month_thread_finished(self):
        self.load_thread = None
        self.load_worker = None
        if self._pending_month_load is not None and not self._closing:
            self._start_pending_month_load()

    @pyqtSlot()
    def _shutdown_month_loading(self):
        self._closing = True
        self._pending_month_load = None
        if self.load_thread is not None:
            self.load_thread.quit()
            self.load_thread.wait()

    def _refresh_complete_view(self):
        """Met à jour l'ensemble de l'affichage."""
        display_data = self.model.get_display_data()
        if display_data:
            self.view.update_complete_display(display_data)
            self.view.update_status_bar("Affichage mis à jour.")
            self.view.scroll_expenses_to_top()

    def _process_gui_events(self):
        """Force la boucle d'événements GUI à traiter les événements pour animer la barre de progression."""
        QApplication.processEvents()

    def _refresh_summary_view(self):
        """Ne met à jour que le récapitulatif."""
        # La liste affichée est la source de vérité du récapitulatif : elle
        # respecte les filtres/tri actifs et ses objets sont mis à jour par
        # ``update_expense`` avant l'arrivée ici.
        summary_data = self.model._calculate_summary_for_list(
            self.model._displayed_depenses
        )
        self.view.update_summary_display(summary_data)

    def _refresh_mois_list(self, select_first=False):
        """Met à jour la liste des mois dans le ComboBox."""
        result = self.model.get_all_mois()
        if result.is_success:
            mois_objects = result.data
            mois_names = [m.nom for m in mois_objects]
            selected_mois = ""
            if self.model.mois_actuel:
                selected_mois = self.model.mois_actuel.nom
            elif select_first and mois_names:
                self._load_mois_async(mois_names[0])
                return
            self.view.update_mois_list(mois_names, selected_mois)

    def _handle_result(self, result, show_success=True):
        """Gère un objet Result retourné par le modèle."""
        if result.is_success:
            if show_success and result.message:
                self.view.update_status_bar(result.message)
        else:
            if result.error:
                self.view.show_error_message(result.error)
                self.view.update_status_bar(f"Erreur: {result.error}", is_error=True)

    # --- AJOUT des deux nouvelles méthodes pour la recherche différée ---
    def handle_search_input_changed(self):
        """
        Appelé à chaque frappe dans le champ de recherche.
        Ne fait que redémarrer le minuteur.
        """
        self.search_timer.start()

    def _perform_search(self):
        """
        Exécute la recherche réelle. Appelé uniquement lorsque le minuteur
        arrive à son terme.
        """
        if self.view:
            search_text = self.view.search_input.text()
            search_date_min = self.view.search_date_min_input.text()
            search_date_max = self.view.search_date_max_input.text()
            search_amount_min = self.view.search_amount_min_input.text() # NOUVEAU
            search_amount_max = self.view.search_amount_max_input.text() # NOUVEAU
            
            self.model.filter_depenses(
                search_text=search_text, 
                search_date_min=search_date_min,
                search_date_max=search_date_max,
                search_amount_min=search_amount_min, # NOUVEAU
                search_amount_max=search_amount_max # NOUVEAU
            )
            
    # --- AJOUT : Nouveau handler pour le clic sur l'émoji ---
    def handle_toggle_expense_type(self, index: int):
        """
        Gère le basculement du type d'une opération (crédit/débit)
        lorsque l'utilisateur clique sur l'émoji.
        """
        result = self.model.toggle_expense_credit_status(index)
        self._handle_result(result, show_success=False)
        # On déclenche une mise à jour des totaux
        self._schedule_live_update()
