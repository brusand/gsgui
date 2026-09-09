#!/usr/bin/env python3
"""
Génération d'un PDF avec les données des acides aminés pour les protéodies
"""

from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
import math

# Données extraites du code JavaScript
MASS = {
    'A': 89, 'C': 121, 'D': 133, 'E': 147, 'F': 165,
    'G': 75, 'H': 155, 'I': 131, 'K': 146, 'L': 131,
    'M': 149, 'N': 132, 'P': 115, 'Q': 146, 'R': 174,
    'S': 105, 'T': 119, 'V': 117, 'W': 204, 'Y': 181
}

AA_TO_NOTE = {
    'G': [57, 77], 'A': [60, 62], 'S': [64, 70], 'P': [65, 69],
    'V': [65, 69], 'T': [65, 69], 'C': [65, 69], 'I': [67, 67],
    'L': [67, 67], 'N': [67, 67], 'D': [67, 67], 'Q': [69, 65],
    'K': [69, 65], 'E': [69, 65], 'M': [69, 65], 'H': [70, 64],
    'F': [71, 63], 'R': [72, 62], 'Y': [72, 62], 'W': [74, 60]
}

# Formules moléculaires des acides aminés
FORMULAS = {
    'A': 'C₃H₇NO₂',    'C': 'C₃H₇NO₂S',   'D': 'C₄H₇NO₄',
    'E': 'C₅H₉NO₄',    'F': 'C₉H₁₁NO₂',   'G': 'C₂H₅NO₂',
    'H': 'C₆H₉N₃O₂',   'I': 'C₆H₁₃NO₂',   'K': 'C₆H₁₄N₂O₂',
    'L': 'C₆H₁₃NO₂',   'M': 'C₅H₁₁NO₂S',  'N': 'C₄H₈N₂O₃',
    'P': 'C₅H₉NO₂',    'Q': 'C₅H₁₀N₂O₃',  'R': 'C₆H₁₄N₄O₂',
    'S': 'C₃H₇NO₃',    'T': 'C₄H₉NO₃',    'V': 'C₅H₁₁NO₂',
    'W': 'C₁₁H₁₂N₂O₂', 'Y': 'C₉H₁₁NO₃'
}

# Noms complets des acides aminés
AA_NAMES = {
    'A': 'Alanine',      'C': 'Cystéine',    'D': 'Acide aspartique',
    'E': 'Acide glutamique', 'F': 'Phénylalanine', 'G': 'Glycine',
    'H': 'Histidine',    'I': 'Isoleucine',  'K': 'Lysine',
    'L': 'Leucine',      'M': 'Méthionine',  'N': 'Asparagine',
    'P': 'Proline',      'Q': 'Glutamine',   'R': 'Arginine',
    'S': 'Sérine',       'T': 'Thréonine',   'V': 'Valine',
    'W': 'Tryptophane',  'Y': 'Tyrosine'
}

NOTE_NAMES = ['Do', 'Do#', 'Ré', 'Ré#', 'Mi', 'Fa', 'Fa#', 'Sol', 'Sol#', 'La', 'La#', 'Si']

def freq_for_midi(midi, a4=440):
    """Calcule la fréquence en Hz pour une note MIDI donnée"""
    return a4 * math.pow(2, (midi - 69) / 12)

def note_name(midi):
    """Retourne le nom de la note (ex: La, Do#, etc.)"""
    octave = (midi // 12) - 1
    note = NOTE_NAMES[midi % 12]
    return f"{note}{octave}"

def midi_to_note_freq(midi, a4=440):
    """Retourne le nom de la note + la fréquence"""
    freq = freq_for_midi(midi, a4)
    name = note_name(midi)
    return name, freq

def generate_pdf(filename='acides_amines_proteodies.pdf', a4=440):
    """Génère le PDF avec le tableau des acides aminés"""

    # Créer le PDF en paysage pour plus de colonnes
    doc = SimpleDocTemplate(filename, pagesize=landscape(A4),
                           leftMargin=1*cm, rightMargin=1*cm,
                           topMargin=1.5*cm, bottomMargin=1.5*cm)

    elements = []
    styles = getSampleStyleSheet()

    # Titre
    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontSize=16,
        textColor=colors.HexColor('#1D9E75'),
        spaceAfter=20,
        alignment=1  # Center
    )

    title = Paragraph("Acides Aminés - Protéodies - Données Sonores", title_style)
    elements.append(title)

    subtitle = Paragraph(f"Diapason: La₄ = {a4} Hz", styles['Normal'])
    elements.append(subtitle)
    elements.append(Spacer(1, 0.5*cm))

    # Préparer les données du tableau
    data = [
        ['Code', 'Nom', 'Formule', 'Masse\n(Da)',
         'Note\nRéelle', 'MIDI\nRéelle', 'Freq\nRéelle (Hz)',
         'Note\nStimulante', 'MIDI\nStim.', 'Freq\nStim. (Hz)',
         'Note\nInhibante', 'MIDI\nInhib.', 'Freq\nInhib. (Hz)']
    ]

    # Trier par ordre alphabétique
    amino_acids = sorted(AA_TO_NOTE.keys())

    for aa in amino_acids:
        mass = MASS.get(aa, 'N/A')
        formula = FORMULAS.get(aa, 'N/A')
        name = AA_NAMES.get(aa, 'N/A')
        notes = AA_TO_NOTE[aa]
        midi_stim = notes[0]
        midi_inh = notes[1]

        # Note réelle = note stimulante (gamme fa = réelle)
        midi_reel = midi_stim
        note_reel, freq_reel = midi_to_note_freq(midi_reel, a4)

        # Note stimulante
        note_stim, freq_stim = midi_to_note_freq(midi_stim, a4)

        # Note inhibante
        note_inh, freq_inh = midi_to_note_freq(midi_inh, a4)

        row = [
            aa,
            name,
            formula,
            str(mass),
            note_reel,
            str(midi_reel),
            f"{freq_reel:.2f}",
            note_stim,
            str(midi_stim),
            f"{freq_stim:.2f}",
            note_inh,
            str(midi_inh),
            f"{freq_inh:.2f}"
        ]
        data.append(row)

    # Créer le tableau
    table = Table(data, repeatRows=1)

    # Style du tableau
    table.setStyle(TableStyle([
        # En-tête
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1D9E75')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 9),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
        ('TOPPADDING', (0, 0), (-1, 0), 8),

        # Corps du tableau
        ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 1), (-1, -1), 8),
        ('ALIGN', (0, 1), (0, -1), 'CENTER'),  # Code
        ('ALIGN', (1, 1), (1, -1), 'LEFT'),    # Nom
        ('ALIGN', (2, 1), (2, -1), 'CENTER'),  # Formule
        ('ALIGN', (3, 1), (-1, -1), 'CENTER'), # Tout le reste

        # Grille
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('LINEBELOW', (0, 0), (-1, 0), 2, colors.HexColor('#1D9E75')),

        # Alternance de couleurs
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F5F5F5')]),

        # Colonnes stimulantes en vert
        ('BACKGROUND', (7, 0), (9, 0), colors.HexColor('#2A9D8F')),
        ('TEXTCOLOR', (7, 0), (9, 0), colors.whitesmoke),

        # Colonnes inhibantes en bleu
        ('BACKGROUND', (10, 0), (12, 0), colors.HexColor('#185FA5')),
        ('TEXTCOLOR', (10, 0), (12, 0), colors.whitesmoke),

        # Padding
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 1), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 5),
    ]))

    elements.append(table)

    # Légende
    elements.append(Spacer(1, 0.5*cm))
    legend_text = """
    <b>Note réelle</b> : Signature moléculaire authentique (gamme naturelle)<br/>
    <b>Note stimulante</b> : Gamme Fa Lydien (énergisant)<br/>
    <b>Note inhibante</b> : Gamme Mi♭ Lydien (calmant)<br/>
    <i>Masse en Daltons (Da). Fréquences calculées avec A₄ = """ + str(a4) + """ Hz.</i>
    """
    legend = Paragraph(legend_text, styles['Normal'])
    elements.append(legend)

    # Générer le PDF
    doc.build(elements)
    print(f"✅ PDF généré : {filename}")

if __name__ == '__main__':
    # Générer avec La4 = 440 Hz (standard)
    generate_pdf('acides_amines_proteodies_440Hz.pdf', a4=440)

    # Générer avec La4 = 432 Hz (Verdi)
    generate_pdf('acides_amines_proteodies_432Hz.pdf', a4=432)

    # Générer avec La4 = 429.62 Hz (Marc Henry)
    generate_pdf('acides_amines_proteodies_429.62Hz.pdf', a4=429.62)

    print("\n🎵 Trois versions générées avec différents diapasons !")
