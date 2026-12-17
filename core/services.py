# core/services.py

import json
import openpyxl
import requests
import datetime
import logging
import math
from pathlib import Path
from typing import List
from dataclasses import asdict
from openpyxl.worksheet.worksheet import Worksheet
from core.database import DatabaseManager
from core.data_models import Result, Depense, DatabaseError

logger = logging.getLogger(__name__)


class ImportCategoryClassifier:
    """Déduit une catégorie à partir du libellé d'une dépense."""

    KEYWORDS_BY_CATEGORY = {
        "Alimentation": [
            "carrefour", "auchan", "leclerc", "casino", "supermarche", "epicerie",
            "boulangerie", "magasin", "superette", "fruit", "legume", "lidl", 
            "bingo", "brkic", "konzum"
        ],
        "Logement": [
            "loyer", "copropriete", "assurance habitation", "eau", "gaz", "electricite",
            "energie", "chauffage", "immobilier", "apartement", "remboursement", "alsace",
            "charges courantes", "pret habitat", "electricite", "assurence habitation"
        ],
        "Transport": [
            "sncf", "uber", "taxi", "essence", "station", "parking", "train", "bus",
            "carburant", "autoroute", "mobilite"
        ],
        "Factures": [
            "orange", "free", "edf", "engie", "internet", "telephone", "mobile", "facture",
            "abonnement", "box", "sfr", "canal+", "impot", "novotel", "google"
        ],
        "Shopping": [
            "amazon", "ikea", "zalando", "decathlon", "boutique", "vetement", "vêtement",
            "chaussure", "mode", "commerce"
        ],
        "Santé": [
            "pharmacie", "docteur", "clinique", "medecin", "dentiste", "optique", "sante",
            "hopital", "cpam", "maladie"
        ],
        "Loisirs": [
            "netflix", "spotify", "cinema", "restaurant", "bar", "festival", "loisir",
            "sortie", "theatre", "theater", "cafe"
        ],
        "Paiement carte": ["paiement carte", "paiement par carte", "carte bancaire"],
        "Retrait": ["retrait", "dab", "distributeur automatique", "atm"],
        "Autres": []
    }

    @staticmethod
    def normalize_label(label: str) -> str:
        if not label:
            return ""
        normalized = str(label).lower()
        for accented, plain in {"é": "e", "è": "e", "à": "a", "ç": "c", "ù": "u"}.items():
            normalized = normalized.replace(accented, plain)
        normalized = ''.join(ch if ch.isalnum() or ch.isspace() else ' ' for ch in normalized)
        return ' '.join(normalized.split())

    @classmethod
    def infer_expense_category(cls, label: str) -> str:
        normalized = cls.normalize_label(label)
        if not normalized:
            return "Autres"

        best_category = "Autres"
        best_score = 0

        for category, keywords in cls.KEYWORDS_BY_CATEGORY.items():
            if category == "Paiement carte" and "cb" in normalized.split():
                return category
            if not keywords:
                continue
            score = 0
            for keyword in keywords:
                normalized_keyword = cls.normalize_label(keyword)
                if normalized_keyword in normalized:
                    score += 2
            if category == "Paiement carte" and score:
                return category
            if score > best_score:
                best_score = score
                best_category = category

        return best_category


class FixedExpenseClassifier:
    """Détecte si une dépense est fixe basée sur des mots-clés."""
    
    FIXED_EXPENSE_KEYWORDS = [
        # Loyer et habitation
        "loyer", "copropriete", "syndic", "charges courantes", "C1008-ALSACE",
        # Services publics
        "edf", "electricite", "gaz", "eau", "engie", "energie", "chauffage",
        # Assurances
        "assurance", "assurence", "mutuelle", "secu", "habitation", "assu.", "assu"
        # Abonnements et communications
        "orange", "free", "sfr", "box", "internet", "telephone", "mobile", "canal", "redbysfr"
        "canal+", "netflix", "spotify", "youtube premium",
        # Transports réguliers
        "navigo", "abonnement", "train", "bus", "metro",
        # Prêts et crédits
        "pret", "crédit", "emprunt", "remboursement", "credit",
        # Santé régulière
        "mutuelle", "pharmacie", "medecin", "docteur",
        # Autres charges régulières
        "cotisation", "adhesion", "licence", "inscription", "salaire", "caf",
    ]

    @staticmethod
    def normalize_label(label: str) -> str:
        if not label:
            return ""
        normalized = str(label).lower()
        for accented, plain in {"é": "e", "è": "e", "à": "a", "ç": "c", "ù": "u"}.items():
            normalized = normalized.replace(accented, plain)
        normalized = ''.join(ch if ch.isalnum() or ch.isspace() else ' ' for ch in normalized)
        return ' '.join(normalized.split())

    @classmethod
    def is_fixed_expense(cls, label: str) -> bool:
        """Retourne True si la dépense est considérée comme fixe."""
        normalized = cls.normalize_label(label)
        if not normalized:
            return False
        
        for keyword in cls.FIXED_EXPENSE_KEYWORDS:
            normalized_keyword = cls.normalize_label(keyword)
            if normalized_keyword in normalized:
                return True
        return False


class BitcoinAPIService:
    """Récupère le cours BTC/EUR, avec une source de secours."""

    @staticmethod
    def _extract_eur_price(data: object) -> object:
        """Extrait un prix BTC/EUR depuis les formats Coinbase ou CoinGecko.

        Le format est détecté à partir de la réponse plutôt que du fournisseur
        configuré. Cela évite qu'une API/proxy renvoie un format différent et
        rend le fallback réellement indépendant de l'ordre des sources.
        """
        if not isinstance(data, dict):
            raise ValueError("Réponse JSON invalide")

        if "data" in data:
            quote = data["data"]
            if not isinstance(quote, dict) or quote.get("currency") != "EUR":
                raise ValueError("Devise inattendue")
            return quote["amount"]

        bitcoin = data.get("bitcoin")
        if not isinstance(bitcoin, dict):
            raise ValueError("Prix Bitcoin absent")
        return bitcoin["eur"]

    def get_price(self) -> Result:
        providers = (
            ("Coinbase", "https://api.coinbase.com/v2/prices/BTC-EUR/spot", None),
            ("CoinGecko", "https://api.coingecko.com/api/v3/simple/price",
             {"ids": "bitcoin", "vs_currencies": "eur"}),
        )
        for name, url, params in providers:
            try:
                response = requests.get(url, params=params, timeout=10)
                response.raise_for_status()
                raw_price = self._extract_eur_price(response.json())
                if isinstance(raw_price, bool):
                    raise ValueError("Prix invalide")
                price = float(raw_price)
                if not math.isfinite(price) or price <= 0:
                    raise ValueError("Prix invalide")
                return Result.success(message=f"Source : {name}", data=price)
            except requests.exceptions.RequestException as exc:
                logger.warning("Source BTC %s indisponible : %s", name, exc)
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                logger.warning("Réponse BTC %s invalide : %s", name, exc)

        return Result.error(
            "Cours BTC/EUR indisponible : aucune source (CoinGecko, Coinbase) "
            "n'a répondu avec un prix valide. Réessayez plus tard."
        )


class ImportExportService:
    """Service pour l'import/export de fichiers."""
    def __init__(self, db_manager: DatabaseManager):
        self.db_manager = db_manager

    def export_month_report_pdf(self, mois_id: int, filepath: Path) -> Result:
        """Crée un rapport PDF complet du mois avec résumé et liste des opérations."""
        try:
            mois = self.db_manager.get_mois_by_id(mois_id)
            if not mois:
                return Result.error("Mois non trouvé pour le rapport PDF.")

            depenses = self.db_manager.get_depenses_by_mois(mois_id)
            try:
                from reportlab.lib import colors
                from reportlab.lib.pagesizes import A4
                from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
                from reportlab.lib.units import mm
                from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
            except ImportError:
                return Result.error("La dépendance 'reportlab' est requise pour générer un PDF. Installez-la avec : pip install reportlab")

            total_revenus = sum(d.montant for d in depenses if d.est_credit)
            total_depenses = sum(d.montant for d in depenses if not d.est_credit)
            total_effectue = sum(d.montant for d in depenses if d.effectue and not d.est_credit)
            total_non_effectue = total_depenses - total_effectue
            total_emprunte = sum(d.montant for d in depenses if d.emprunte)
            total_depenses_fixes = sum(d.montant for d in depenses if not d.est_credit and d.est_fixe)
            argent_restant = total_revenus - total_depenses

            doc = SimpleDocTemplate(str(filepath), pagesize=A4, rightMargin=15*mm, leftMargin=15*mm, topMargin=12*mm, bottomMargin=12*mm)
            styles = getSampleStyleSheet()
            title_style = ParagraphStyle('Title', parent=styles['Title'], fontSize=18, leading=22, spaceAfter=10, textColor=colors.HexColor('#1f2937'))
            section_style = ParagraphStyle('Section', parent=styles['Heading2'], fontSize=12, leading=14, spaceAfter=6, textColor=colors.HexColor('#111827'))
            normal_style = ParagraphStyle('NormalBold', parent=styles['BodyText'], fontSize=9, leading=11)
            cell_style = ParagraphStyle(
                'CellBody',
                parent=styles['BodyText'],
                fontSize=7,
                leading=9,
                wordWrap='CJK',
                borderPadding=2,
                alignment=1
            )

            story = []
            story.append(Paragraph(f"Rapport du mois : {mois.nom}", title_style))
            story.append(Paragraph(f"Date de génération : {datetime.datetime.now().strftime('%d/%m/%Y %H:%M')}", normal_style))
            story.append(Spacer(1, 8))

            summary_data = [
                ["Total revenus", f"{total_revenus:.2f} €"],
                ["Total dépenses", f"{total_depenses:.2f} €"],
                ["Dépenses effectuées", f"{total_effectue:.2f} €"],
                ["Dépenses non effectuées", f"{total_non_effectue:.2f} €"],
                ["Dépenses fixes", f"{total_depenses_fixes:.2f} €"],
                ["Montant emprunté", f"{total_emprunte:.2f} €"],
                ["Argent restant", f"{argent_restant:.2f} €"],
            ]
            summary_table = Table(summary_data, colWidths=[90*mm, 55*mm])
            summary_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e5e7eb')),
                ('TEXTCOLOR', (0, 0), (-1, -1), colors.HexColor('#111827')),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#d1d5db')),
                ('FONTNAME', (0, 0), (-1, -1), 'Helvetica'),
                ('FONTSIZE', (0, 0), (-1, -1), 9),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f9fafb')]),
            ]))
            story.append(Paragraph("Résumé", section_style))
            story.append(summary_table)
            story.append(Spacer(1, 12))

            story.append(Paragraph("Détails des opérations", section_style))
            if depenses:
                rows = [["Date", "Nom", "Catégorie", "Montant", "Type", "Payé", "Fixe"]]
                for d in sorted(depenses, key=lambda x: x.date_depense if x.date_depense else '', reverse=True):
                    montant_style = ParagraphStyle(
                        'AmountCell',
                        parent=cell_style,
                        textColor=colors.HexColor('#16a34a') if d.est_credit else colors.HexColor('#111827'),
                        fontName='Helvetica-Bold' if d.est_credit else 'Helvetica',
                        fontSize=7,
                        leading=9,
                        alignment=2,
                    )
                    rows.append([
                        Paragraph(d.date_depense, cell_style),
                        Paragraph(d.nom, cell_style),
                        Paragraph(d.categorie, cell_style),
                        Paragraph(f"{d.montant:.2f} €", montant_style),
                        Paragraph('Revenu' if d.est_credit else 'Dépense', cell_style),
                        Paragraph('Oui' if d.effectue else 'Non', cell_style),
                        Paragraph('Oui' if d.est_fixe else 'Non', cell_style),
                    ])
                detail_table = Table(
                    rows,
                    colWidths=[18*mm, 48*mm, 30*mm, 18*mm, 18*mm, 14*mm, 12*mm],
                    repeatRows=1
                )
                detail_table.setStyle(TableStyle([
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dbeafe')),
                    ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
                    ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                    ('ALIGN', (3, 1), (3, -1), 'RIGHT'),
                    ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
                    ('LEFTPADDING', (0, 0), (-1, -1), 3),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 3),
                    ('TOPPADDING', (0, 0), (-1, -1), 3),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
                ]))
                story.append(detail_table)
            else:
                story.append(Paragraph("Aucune opération enregistrée pour ce mois.", normal_style))

            doc.build(story)
            return Result.success(f"Rapport PDF généré : {filepath.name}")

        except Exception as e:
            logger.error(f"Erreur inattendue lors de la génération du rapport PDF: {e}")
            return Result.error(f"Une erreur inattendue est survenue lors de la génération du PDF: {e}")

    def export_month_report_pdf_sorted_by_amount(self, mois_id: int, filepath: Path) -> Result:
        """Crée un rapport PDF complet du mois avec les opérations triées par montant décroissant."""
        try:
            mois = self.db_manager.get_mois_by_id(mois_id)
            if not mois:
                return Result.error("Mois non trouvé pour le rapport PDF.")

            depenses = self.db_manager.get_depenses_by_mois(mois_id)
            try:
                from reportlab.lib import colors
                from reportlab.lib.pagesizes import A4
                from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
                from reportlab.lib.units import mm
                from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
            except ImportError:
                return Result.error("La dépendance 'reportlab' est requise pour générer un PDF. Installez-la avec : pip install reportlab")

            total_revenus = sum(d.montant for d in depenses if d.est_credit)
            total_depenses = sum(d.montant for d in depenses if not d.est_credit)
            total_effectue = sum(d.montant for d in depenses if d.effectue and not d.est_credit)
            total_non_effectue = total_depenses - total_effectue
            total_emprunte = sum(d.montant for d in depenses if d.emprunte)
            total_depenses_fixes = sum(d.montant for d in depenses if not d.est_credit and d.est_fixe)
            argent_restant = total_revenus - total_depenses

            doc = SimpleDocTemplate(str(filepath), pagesize=A4, rightMargin=15*mm, leftMargin=15*mm, topMargin=12*mm, bottomMargin=12*mm)
            styles = getSampleStyleSheet()
            title_style = ParagraphStyle('Title', parent=styles['Title'], fontSize=18, leading=22, spaceAfter=10, textColor=colors.HexColor('#1f2937'))
            section_style = ParagraphStyle('Section', parent=styles['Heading2'], fontSize=12, leading=14, spaceAfter=6, textColor=colors.HexColor('#111827'))
            normal_style = ParagraphStyle('NormalBold', parent=styles['BodyText'], fontSize=9, leading=11)
            cell_style = ParagraphStyle(
                'CellBody',
                parent=styles['BodyText'],
                fontSize=7,
                leading=9,
                wordWrap='CJK',
                borderPadding=2,
                alignment=1
            )

            story = []
            story.append(Paragraph(f"Rapport du mois : {mois.nom} (trié par montant desc)", title_style))
            story.append(Paragraph(f"Date de génération : {datetime.datetime.now().strftime('%d/%m/%Y %H:%M')}", normal_style))
            story.append(Spacer(1, 8))

            summary_data = [
                ["Total revenus", f"{total_revenus:.2f} €"],
                ["Total dépenses", f"{total_depenses:.2f} €"],
                ["Dépenses effectuées", f"{total_effectue:.2f} €"],
                ["Dépenses non effectuées", f"{total_non_effectue:.2f} €"],
                ["Dépenses fixes", f"{total_depenses_fixes:.2f} €"],
                ["Montant emprunté", f"{total_emprunte:.2f} €"],
                ["Argent restant", f"{argent_restant:.2f} €"],
            ]
            summary_table = Table(summary_data, colWidths=[90*mm, 55*mm])
            summary_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e5e7eb')),
                ('TEXTCOLOR', (0, 0), (-1, -1), colors.HexColor('#111827')),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#d1d5db')),
                ('FONTNAME', (0, 0), (-1, -1), 'Helvetica'),
                ('FONTSIZE', (0, 0), (-1, -1), 9),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f9fafb')]),
            ]))
            story.append(Paragraph("Résumé", section_style))
            story.append(summary_table)
            story.append(Spacer(1, 12))

            story.append(Paragraph("Détails des opérations (triées par montant décroissant)", section_style))
            if depenses:
                rows = [["Date", "Nom", "Catégorie", "Montant", "Type", "Payé", "Fixe"]]
                for d in sorted(depenses, key=lambda x: x.montant if x.montant is not None else 0.0, reverse=True):
                    montant_style = ParagraphStyle(
                        'AmountCell',
                        parent=cell_style,
                        textColor=colors.HexColor('#16a34a') if d.est_credit else colors.HexColor('#111827'),
                        fontName='Helvetica-Bold' if d.est_credit else 'Helvetica',
                        fontSize=7,
                        leading=9,
                        alignment=2,
                    )
                    rows.append([
                        Paragraph(d.date_depense or "", cell_style),
                        Paragraph(d.nom or "", cell_style),
                        Paragraph(d.categorie or "", cell_style),
                        Paragraph(f"{d.montant:.2f} €", montant_style),
                        Paragraph('Revenu' if d.est_credit else 'Dépense', cell_style),
                        Paragraph('Oui' if d.effectue else 'Non', cell_style),
                        Paragraph('Oui' if d.est_fixe else 'Non', cell_style),
                    ])
                detail_table = Table(
                    rows,
                    colWidths=[18*mm, 48*mm, 30*mm, 18*mm, 18*mm, 14*mm, 12*mm],
                    repeatRows=1
                )
                detail_table.setStyle(TableStyle([
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dbeafe')),
                    ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
                    ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                    ('ALIGN', (3, 1), (3, -1), 'RIGHT'),
                    ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
                    ('LEFTPADDING', (0, 0), (-1, -1), 3),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 3),
                    ('TOPPADDING', (0, 0), (-1, -1), 3),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
                ]))
                story.append(detail_table)
            else:
                story.append(Paragraph("Aucune opération enregistrée pour ce mois.", normal_style))

            doc.build(story)
            return Result.success(f"Rapport PDF généré : {filepath.name}")

        except Exception as e:
            logger.error(f"Erreur inattendue lors de la génération du rapport PDF trié par montant: {e}")
            return Result.error(f"Une erreur inattendue est survenue lors de la génération du PDF: {e}")

    def export_to_json(self, mois_id: int, filepath: Path) -> Result:
        """Exporte les données d'un mois (salaire et dépenses) vers un fichier JSON."""
        try:
            mois_details = self.db_manager.get_mois_by_id(mois_id)
            if not mois_details:
                return Result.error("Mois non trouvé pour l'export.")
            
            depenses = self.db_manager.get_depenses_by_mois(mois_id)
            
            # --- CORRECTION ---
            # On utilise asdict(dep) pour les dataclasses au lieu de dep._asdict()
            depenses_data = [asdict(dep) for dep in depenses]
            
            # Structure des données pour le fichier JSON
            data_to_export = {
                "mois": {
                    "nom": mois_details.nom,
                    "salaire": mois_details.salaire
                },
                "depenses": depenses_data
            }

            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(data_to_export, f, indent=4, ensure_ascii=False)
            
            return Result.success(f"Export réussi vers {filepath.name}")

        except Exception as e:
            logger.error(f"Erreur inattendue lors de l'export JSON: {e}")
            return Result.error(f"Une erreur inattendue est survenue: {e}")

    def import_from_json(self, filepath: Path, new_mois_name: str) -> Result:
        """Importe un fichier JSON pour créer un nouveau mois et ses dépenses."""
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)

            if 'depenses' not in data:
                return Result.error("Structure JSON invalide : clé 'depenses' manquante.")

            salaire = data.get('mois', {}).get('salaire', 0.0)
            if isinstance(salaire, bool):
                return Result.error("Le salaire du fichier JSON est invalide.")
            salaire = float(salaire)
            if not math.isfinite(salaire) or salaire < 0:
                return Result.error("Le salaire du fichier JSON est invalide.")
            
            depenses_a_importer = []
            for dep_data in data['depenses']:
                raw_amount = dep_data.get('montant', 0.0)
                if isinstance(raw_amount, bool):
                    return Result.error("Un montant du fichier JSON est invalide.")
                amount = float(raw_amount)
                if not math.isfinite(amount) or amount < 0:
                    return Result.error("Un montant du fichier JSON est invalide.")
                depenses_a_importer.append(Depense(
                    nom=dep_data.get('nom', 'Dépense sans nom'),
                    montant=amount,
                    categorie=dep_data.get('categorie', 'Autres'),
                    date_depense=dep_data.get('date_depense', datetime.datetime.now().strftime('%d/%m/%Y')),
                    est_credit=dep_data.get('est_credit', False),
                    effectue=dep_data.get('effectue', False),
                    emprunte=dep_data.get('emprunte', False),
                    est_fixe=dep_data.get('est_fixe', False)
                ))
            
            # On appelle la méthode transactionnelle
            self.db_manager.import_new_mois(new_mois_name, salaire, depenses_a_importer)
            
            return Result.success(f"Import réussi: {len(depenses_a_importer)} dépenses ajoutées à '{new_mois_name}'.")

        except FileNotFoundError:
            return Result.error("Fichier non trouvé.")
        except json.JSONDecodeError as e:
            return Result.error(f"Erreur de décodage JSON : {e}")
        except DatabaseError as e:
            return Result.error(str(e)) # L'erreur de la DB remonte ici
        except Exception as e:
            logger.error(f"Erreur inattendue lors de l'import JSON: {e}")
            return Result.error(f"Une erreur inattendue est survenue: {e}")

    def import_from_excel(self, filepath: Path, new_mois_name: str, progress_callback=None) -> Result:
        """
        Lit un fichier Excel, crée un nouveau mois et y importe les opérations.
        Les crédits sont sommés et définissent le salaire initial du mois.
        """
        try:
            workbook = openpyxl.load_workbook(filepath, read_only=True)
            sheet: Worksheet = workbook.active
            
            header_row_index = -1
            col_indices = {}

            # Recherche de la ligne d'en-tête à partir de la ligne 10
            for i in range(1, sheet.max_row + 1): # On commence à la ligne 1 pour plus de flexibilité
                row_values = [str(cell.value).strip() if cell.value else "" for cell in sheet[i]]
                date_header = next(
                    (header for header in ("Date", "Date d'opération") if header in row_values),
                    None,
                )
                if "Libellé" in row_values and date_header:
                    header_row_index = i
                    col_indices["nom"] = row_values.index("Libellé")
                    col_indices["date"] = row_values.index(date_header)
                    if "Débit euros" in row_values:
                        col_indices["debit"] = row_values.index("Débit euros")
                    if "Crédit euros" in row_values:
                        col_indices["credit"] = row_values.index("Crédit euros")
                    break
            
            if header_row_index == -1:
                return Result.error(
                    "En-tête non trouvé. Vérifiez que les colonnes 'Libellé' et "
                    "'Date' ou 'Date d'opération' existent."
                )

            # On lit d'abord toutes les lignes en mémoire pour connaître le total
            rows_to_process = list(sheet.iter_rows(min_row=header_row_index + 1))
            total_rows = len(rows_to_process)
            if total_rows == 0:
                return Result.error("Aucune donnée trouvée après l'en-tête.")

            operations_a_importer: List[Depense] = []

            # On parcourt les lignes pré-chargées
            for row_index, row in enumerate(rows_to_process):

                cells = [cell.value for cell in row]
                nom = cells[col_indices["nom"]]
                date_val = cells[col_indices["date"]]
                debit_val = cells[col_indices.get("debit", -1)] if "debit" in col_indices else None
                credit_val = cells[col_indices.get("credit", -1)] if "credit" in col_indices else None

                if not nom or not date_val:
                    continue

                date_depense_str = ""
                if isinstance(date_val, datetime.datetime):
                    date_depense_str = date_val.strftime('%d/%m/%Y')
                else:
                    date_depense_str = str(date_val)

                montant, est_credit = 0.0, False
                try:
                    if "credit" in col_indices and credit_val and float(credit_val) > 0:
                        montant, est_credit = float(credit_val), True
                        categorie = "Revenue"
                    elif "debit" in col_indices and debit_val and float(debit_val) > 0:
                        montant, est_credit = float(debit_val), False
                        categorie = ImportCategoryClassifier.infer_expense_category(str(nom))
                    else:
                        continue
                except (ValueError, TypeError):
                    logger.warning(f"Ligne {row_index + header_row_index + 2} ignorée: montant invalide.")
                    continue

                operations_a_importer.append(
                    Depense(
                        nom=str(nom).strip(),
                        montant=montant,
                        categorie=categorie,
                        date_depense=date_depense_str,
                        est_credit=est_credit,
                        effectue=True,
                        emprunte=False,
                        est_fixe=FixedExpenseClassifier.is_fixed_expense(str(nom))
                    )
                )

            # 1. On calcule le total des crédits qui servira de salaire initial
            salaire_initial = sum(op.montant for op in operations_a_importer if op.est_credit)

            # 2. On appelle notre méthode transactionnelle unique
            self.db_manager.import_new_mois(new_mois_name, salaire_initial, operations_a_importer)

            return Result.success(f"{len(operations_a_importer)} opérations importées dans '{new_mois_name}'.")

        except FileNotFoundError:
            return Result.error("Fichier Excel non trouvé.")
        except Exception as e:
            logger.error(f"Erreur inattendue lors de l'import Excel: {e}")
            return Result.error(f"Une erreur inattendue est survenue: {e}")
