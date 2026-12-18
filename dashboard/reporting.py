from datetime import datetime
from io import BytesIO
import json
from xml.sax.saxutils import escape as xml_escape

from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from django.utils import timezone

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .models import Achievement, Faculty, MeritRule, Student


STANDARD_REPORT_CATEGORIES = [
    'Hackathon',
    'Workshop',
    'Internship',
    'Paper Presentation',
    'Technical Competition',
    'Seminar',
    'Project Competition',
    'Conference',
    'Other',
]

SORT_MAPPING = {
    '-date': ('-achievement_date', '-created_at'),
    'date': ('achievement_date', 'created_at'),
    'student': ('student__name', '-achievement_date'),
    '-student': ('-student__name', '-achievement_date'),
    'usn': ('student__roll_no', '-achievement_date'),
    '-usn': ('-student__roll_no', '-achievement_date'),
    'category': ('rule__category', '-achievement_date'),
    'status': ('status', '-achievement_date'),
}


def _parse_date(date_str):
    if not date_str:
        return None
    try:
        return datetime.strptime(date_str.strip(), '%Y-%m-%d').date()
    except ValueError:
        return None


def _build_querystring(params, exclude_keys=()):
    query = params.copy()
    for key in exclude_keys:
        query.pop(key, None)
    return query.urlencode()


def get_report_categories():
    """Return required standard categories merged with any existing MeritRule categories."""
    categories = list(STANDARD_REPORT_CATEGORIES)
    seen = {cat.lower() for cat in categories}
    for db_cat in MeritRule.objects.values_list('category', flat=True).order_by('category'):
        if db_cat and db_cat.lower() not in seen:
            categories.append(db_cat)
            seen.add(db_cat.lower())
    return categories


def get_department_display_name():
    """Determine department display label dynamically from Faculty and Student records."""
    depts = set()
    for dept in Faculty.objects.exclude(department='').values_list('department', flat=True):
        if dept and dept.strip():
            depts.add(dept.strip())
    for dept in Student.objects.exclude(department='').values_list('department', flat=True):
        if dept and dept.strip():
            depts.add(dept.strip())

    sorted_depts = sorted(depts)
    if len(sorted_depts) == 1:
        return f"Department of {sorted_depts[0]}"
    if len(sorted_depts) > 1:
        return f"Departments: {', '.join(sorted_depts)}"
    return "All Departments"


def filter_achievements_queryset(params):
    """Apply report filters and sorting dynamically against Achievement database records."""
    qs = Achievement.objects.select_related('student', 'rule', 'verified_by').all()

    from_date = _parse_date(params.get('from_date', ''))
    to_date = _parse_date(params.get('to_date', ''))
    category = params.get('category', '').strip()
    student_usn = params.get('student_usn', '').strip()
    student_name = params.get('student_name', '').strip()
    status = params.get('status', '').strip().upper()
    sort_key = params.get('sort', '-date').strip()

    if from_date:
        qs = qs.filter(achievement_date__gte=from_date)
    if to_date:
        qs = qs.filter(achievement_date__lte=to_date)
    if category and category.upper() != 'ALL':
        qs = qs.filter(rule__category__iexact=category)
    if student_usn:
        qs = qs.filter(student__roll_no__icontains=student_usn)
    if student_name:
        qs = qs.filter(student__name__icontains=student_name)
    if status and status != 'ALL':
        qs = qs.filter(status=status)

    order_fields = SORT_MAPPING.get(sort_key, SORT_MAPPING['-date'])
    qs = qs.order_by(*order_fields)

    filters_meta = {
        'from_date': params.get('from_date', '').strip(),
        'to_date': params.get('to_date', '').strip(),
        'from_date_obj': from_date,
        'to_date_obj': to_date,
        'category': category if category and category.upper() != 'ALL' else 'ALL',
        'student_usn': student_usn,
        'student_name': student_name,
        'status': status if status in {'VERIFIED', 'PENDING', 'REJECTED'} else 'ALL',
        'sort': sort_key if sort_key in SORT_MAPPING else '-date',
    }
    return qs, filters_meta


def compute_report_summary(qs):
    """Calculate summary statistics dynamically from a filtered Achievement queryset."""
    category_counts = list(
        qs.values('rule__category')
        .annotate(count=Count('id'))
        .order_by('-count', 'rule__category')
    )
    return {
        'total_achievements': qs.count(),
        'total_unique_students': qs.values('student_id').distinct().count(),
        'verified_count': qs.filter(status='VERIFIED').count(),
        'pending_count': qs.filter(status='PENDING').count(),
        'rejected_count': qs.filter(status='REJECTED').count(),
        'category_counts': category_counts,
    }


def filter_students_by_count(params):
    """Filter students dynamically by minimum achievement count within optional category/date bounds."""
    count_category = params.get('count_category', '').strip()
    raw_min = params.get('min_count', '').strip()
    count_from = _parse_date(params.get('count_from_date', ''))
    count_to = _parse_date(params.get('count_to_date', ''))

    try:
        min_count = max(1, int(raw_min)) if raw_min else 1
    except ValueError:
        min_count = 1

    ach_filter = Q()
    if count_category and count_category.upper() != 'ALL':
        ach_filter &= Q(achievements__rule__category__iexact=count_category)
    if count_from:
        ach_filter &= Q(achievements__achievement_date__gte=count_from)
    if count_to:
        ach_filter &= Q(achievements__achievement_date__lte=count_to)

    students_qs = (
        Student.objects.annotate(
            filtered_ach_count=Count('achievements', filter=ach_filter, distinct=True)
        )
        .filter(filtered_ach_count__gte=min_count)
        .order_by('-filtered_ach_count', 'name')
    )

    meta = {
        'count_category': count_category if count_category and count_category.upper() != 'ALL' else 'ALL',
        'min_count': raw_min if raw_min else '1',
        'min_count_val': min_count,
        'count_from_date': params.get('count_from_date', '').strip(),
        'count_to_date': params.get('count_to_date', '').strip(),
        'count_from_obj': count_from,
        'count_to_obj': count_to,
    }
    return list(students_qs), meta


def build_dashboard_enhancement_context(request):
    """Build shared Student Achievement History and Achievement Reports context for Faculty/HOD."""
    params = request.GET

    # --- Section 1: Student Achievement History ---
    search_q = params.get('search_q', '').strip()
    selected_student_id = params.get('student_id', '').strip()

    all_achievements = Achievement.objects.select_related('student', 'rule', 'verified_by').order_by(
        '-achievement_date', '-created_at'
    )

    matching_students = Student.objects.none()
    if search_q:
        matching_students = Student.objects.filter(
            Q(name__icontains=search_q) | Q(roll_no__icontains=search_q)
        ).annotate(total_ach=Count('achievements')).order_by('name')
        history_qs = all_achievements.filter(
            Q(student__name__icontains=search_q) | Q(student__roll_no__icontains=search_q)
        )
    else:
        history_qs = all_achievements

    selected_student = None
    selected_student_achievements = Achievement.objects.none()
    if selected_student_id:
        try:
            selected_student = Student.objects.get(pk=int(selected_student_id))
            selected_student_achievements = (
                selected_student.achievements.select_related('rule', 'verified_by')
                .order_by('-achievement_date', '-created_at')
            )
        except (ValueError, Student.DoesNotExist):
            selected_student = None

    history_paginator = Paginator(history_qs, 10)
    history_page_obj = history_paginator.get_page(params.get('history_page', 1))

    # --- Section 2: Achievement Reports ---
    report_qs, report_filters = filter_achievements_queryset(params)
    report_summary = compute_report_summary(report_qs)
    report_paginator = Paginator(report_qs, 10)
    report_page_obj = report_paginator.get_page(params.get('report_page', 1))

    report_applied = any(
        bool(params.get(k, '').strip())
        for k in ('from_date', 'to_date', 'category', 'student_usn', 'student_name', 'status', 'sort', 'report_page')
    )

    # --- Achievement Count-Based Filtering ---
    count_applied = bool(params.get('count_filter')) or any(
        bool(params.get(k, '').strip())
        for k in ('count_category', 'min_count', 'count_from_date', 'count_to_date')
    )
    count_results = []
    count_filters = {
        'count_category': 'ALL',
        'min_count': '',
        'min_count_val': 1,
        'count_from_date': '',
        'count_to_date': '',
    }
    if count_applied:
        count_results, count_filters = filter_students_by_count(params)

    # Determine which section to smoothly scroll to after GET reload
    active_section = params.get('section', '').strip()
    if not active_section:
        if selected_student or search_q or params.get('history_page'):
            active_section = 'student-history-section'
        elif count_applied:
            active_section = 'count-report-section'
        elif report_applied:
            active_section = 'achievement-reports-section'

    return {
        'report_categories': get_report_categories(),
        'search_q': search_q,
        'matching_students': matching_students,
        'selected_student': selected_student,
        'selected_student_achievements': selected_student_achievements,
        'history_page_obj': history_page_obj,
        'history_total_count': history_qs.count(),
        'report_page_obj': report_page_obj,
        'report_summary': report_summary,
        'report_filters': report_filters,
        'report_applied': report_applied,
        'count_applied': count_applied,
        'count_results': count_results,
        'count_filters': count_filters,
        'history_querystring': _build_querystring(params, exclude_keys=('history_page',)),
        'history_clear_student_qs': _build_querystring(params, exclude_keys=('student_id',)),
        'report_querystring': _build_querystring(params, exclude_keys=('report_page',)),
        'sort_querystring': _build_querystring(params, exclude_keys=('sort', 'report_page')),
        'pdf_querystring': _build_querystring(
            params,
            exclude_keys=(
                'history_page', 'report_page', 'student_id', 'search_q',
                'count_filter', 'count_category', 'min_count', 'count_from_date', 'count_to_date', 'section',
            ),
        ),
        'count_pdf_querystring': _build_querystring(
            params,
            exclude_keys=(
                'history_page', 'report_page', 'student_id', 'search_q',
                'from_date', 'to_date', 'category', 'student_usn', 'student_name', 'status', 'sort', 'section',
            ),
        ),
        'active_section': active_section,
    }


def build_hod_analytics_context():
    """Calculate dynamic department-wide achievement analytics for the HOD Dashboard."""
    all_ach = Achievement.objects.all()
    total_achievements = all_ach.count()
    students_with_ach = Student.objects.filter(achievements__isnull=False).distinct().count()

    hackathons = all_ach.filter(rule__category__iexact='Hackathon').count()
    workshops = all_ach.filter(rule__category__iexact='Workshop').count()
    internships = all_ach.filter(rule__category__iexact='Internship').count()
    competitions = all_ach.filter(
        Q(rule__category__iexact='Technical Competition') | Q(rule__category__iexact='Competition')
    ).count()

    most_active_qs = (
        Student.objects.annotate(total_ach=Count('achievements'))
        .filter(total_ach__gt=0)
        .order_by('-total_ach', 'name')[:5]
    )
    most_active_students = [
        {
            'student': st,
            'total_ach': st.total_ach,
            'verified_ach': st.get_verified_achievements(),
            'merit_points': st.get_merit_points(),
        }
        for st in most_active_qs
    ]

    cat_rows = list(
        all_ach.values('rule__category')
        .annotate(count=Count('id'))
        .order_by('-count', 'rule__category')
    )
    category_distribution = []
    for row in cat_rows:
        pct = round((row['count'] / total_achievements) * 100, 1) if total_achievements else 0
        category_distribution.append({
            'category': row['rule__category'],
            'count': row['count'],
            'percentage': pct,
        })

    month_rows = list(
        all_ach.annotate(month=TruncMonth('achievement_date'))
        .values('month')
        .annotate(count=Count('id'))
        .order_by('month')
    )
    monthly_trends = [
        {
            'month_label': row['month'].strftime('%b %Y') if row['month'] else 'Unknown',
            'count': row['count'],
        }
        for row in month_rows
    ]

    return {
        'analytics_total_achievements': total_achievements,
        'analytics_students_with_achievements': students_with_ach,
        'analytics_hackathons': hackathons,
        'analytics_workshops': workshops,
        'analytics_internships': internships,
        'analytics_competitions': competitions,
        'most_active_students': most_active_students,
        'category_distribution': category_distribution,
        'monthly_trends': monthly_trends,
        'analytics_category_labels_json': json.dumps([c['category'] for c in category_distribution]),
        'analytics_category_counts_json': json.dumps([c['count'] for c in category_distribution]),
        'analytics_month_labels_json': json.dumps([m['month_label'] for m in monthly_trends]),
        'analytics_month_counts_json': json.dumps([m['count'] for m in monthly_trends]),
    }


class _NumberedCanvas(canvas.Canvas):
    """Canvas subclass that renders page numbers ('Page X of Y') and footer timestamp."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(total_pages)
            super().showPage()
        super().save()

    def _draw_footer(self, page_count):
        width, _ = self._pagesize
        self.saveState()
        self.setStrokeColor(colors.HexColor('#cbd5e1'))
        self.setLineWidth(0.6)
        self.line(15 * mm, 14 * mm, width - 15 * mm, 14 * mm)
        self.setFont('Times-Roman', 9)
        self.setFillColor(colors.HexColor('#475569'))
        generated_str = timezone.localtime(timezone.now()).strftime('%d %b %Y, %I:%M %p')
        self.drawString(15 * mm, 9 * mm, f"Vidya Setu — Digital Merit Wallet | Generated: {generated_str}")
        self.drawRightString(width - 15 * mm, 9 * mm, f"Page {self._pageNumber} of {page_count}")
        self.restoreState()


def _format_date_range(from_str, to_str):
    if from_str and to_str:
        return f"{from_str} to {to_str}"
    if from_str:
        return f"From {from_str}"
    if to_str:
        return f"Up to {to_str}"
    return "All Dates"


def _build_pdf_styles():
    styles = getSampleStyleSheet()
    return {
        'title': ParagraphStyle(
            'ReportTitle',
            parent=styles['Heading1'],
            fontName='Times-Bold',
            fontSize=17,
            textColor=colors.HexColor('#1e3a8a'),
            spaceAfter=2,
        ),
        'subtitle': ParagraphStyle(
            'ReportSubtitle',
            parent=styles['Normal'],
            fontName='Times-Roman',
            fontSize=11,
            textColor=colors.HexColor('#334155'),
            spaceAfter=8,
        ),
        'section': ParagraphStyle(
            'SectionHeader',
            parent=styles['Heading2'],
            fontName='Times-Bold',
            fontSize=12,
            textColor=colors.HexColor('#1e3a8a'),
            spaceBefore=8,
            spaceAfter=5,
        ),
        'cell': ParagraphStyle(
            'CellText',
            parent=styles['Normal'],
            fontName='Times-Roman',
            fontSize=9,
            leading=11,
            textColor=colors.HexColor('#0f172a'),
        ),
        'cell_bold': ParagraphStyle(
            'CellBold',
            parent=styles['Normal'],
            fontName='Times-Bold',
            fontSize=9,
            leading=11,
            textColor=colors.HexColor('#ffffff'),
        ),
        'meta': ParagraphStyle(
            'MetaText',
            parent=styles['Normal'],
            fontName='Times-Roman',
            fontSize=10,
            leading=13,
            textColor=colors.HexColor('#1e293b'),
        ),
    }


def generate_achievement_report_pdf(achievements_qs, filters_meta, summary, department_name):
    """Build and return a formatted PDF response for filtered Student Achievement records."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=14 * mm,
        bottomMargin=18 * mm,
        title="Vidya Setu Student Achievement Report",
    )
    st = _build_pdf_styles()
    elements = []

    generated_date = timezone.localtime(timezone.now()).strftime('%d %b %Y, %I:%M %p')
    date_range_label = _format_date_range(filters_meta.get('from_date'), filters_meta.get('to_date'))
    category_label = 'All Categories' if filters_meta.get('category') == 'ALL' else filters_meta.get('category')
    status_label = 'All Statuses' if filters_meta.get('status') == 'ALL' else filters_meta.get('status').title()

    # A. Report Header
    safe_dept = xml_escape(department_name)
    safe_date_range = xml_escape(date_range_label)
    safe_category = xml_escape(category_label)
    safe_status = xml_escape(status_label)
    safe_usn = xml_escape(filters_meta.get('student_usn') or 'Any USN')
    safe_name = xml_escape(filters_meta.get('student_name') or 'Any Name')

    elements.append(Paragraph("Vidya Setu — Digital Merit Wallet", st['title']))
    elements.append(Paragraph(f"{safe_dept} &nbsp;|&nbsp; Student Achievement Report", st['subtitle']))

    meta_rows = [
        [
            Paragraph("<b>Institution:</b> Vidya Setu Institution", st['meta']),
            Paragraph(f"<b>Department:</b> {safe_dept}", st['meta']),
        ],
        [
            Paragraph(f"<b>Date Range:</b> {safe_date_range}", st['meta']),
            Paragraph(f"<b>Category:</b> {safe_category} &nbsp;|&nbsp; <b>Status:</b> {safe_status}", st['meta']),
        ],
        [
            Paragraph(
                f"<b>Student Filters:</b> {safe_usn} / {safe_name}",
                st['meta'],
            ),
            Paragraph(f"<b>Report Generated:</b> {xml_escape(generated_date)}", st['meta']),
        ],
    ]
    meta_table = Table(meta_rows, colWidths=[132 * mm, 135 * mm])
    meta_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
        ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#cbd5e1')),
        ('INNERGRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#e2e8f0')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
    ]))
    elements.append(meta_table)
    elements.append(Spacer(1, 6 * mm))

    # B. Summary Statistics
    elements.append(Paragraph("Summary Statistics", st['section']))
    summary_data = [
        [
            Paragraph("Total Unique Students", st['cell_bold']),
            Paragraph("Total Achievements", st['cell_bold']),
            Paragraph("Verified Achievements", st['cell_bold']),
            Paragraph("Pending Achievements", st['cell_bold']),
        ],
        [
            Paragraph(str(summary['total_unique_students']), st['meta']),
            Paragraph(str(summary['total_achievements']), st['meta']),
            Paragraph(str(summary['verified_count']), st['meta']),
            Paragraph(str(summary['pending_count']), st['meta']),
        ],
    ]
    summary_table = Table(summary_data, colWidths=[66.75 * mm] * 4)
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e3a8a')),
        ('BACKGROUND', (0, 1), (-1, 1), colors.HexColor('#eff6ff')),
        ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#1e3a8a')),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
    ]))
    elements.append(summary_table)

    if summary['category_counts']:
        elements.append(Spacer(1, 3 * mm))
        cat_summary_text = " &nbsp;&bull;&nbsp; ".join(
            f"<b>{xml_escape(str(row['rule__category']))}:</b> {row['count']}" for row in summary['category_counts']
        )
        elements.append(Paragraph(f"<b>Category-wise Statistics:</b> {cat_summary_text}", st['meta']))

    elements.append(Spacer(1, 5 * mm))

    # C. Detailed Student Records
    elements.append(Paragraph("Detailed Student Achievement Records", st['section']))

    records = list(achievements_qs)
    if records:
        table_data = [[
            Paragraph("Sl. No.", st['cell_bold']),
            Paragraph("Student Name", st['cell_bold']),
            Paragraph("USN", st['cell_bold']),
            Paragraph("Achievement Title", st['cell_bold']),
            Paragraph("Category", st['cell_bold']),
            Paragraph("Event Date", st['cell_bold']),
            Paragraph("Status", st['cell_bold']),
        ]]
        for idx, ach in enumerate(records, start=1):
            table_data.append([
                Paragraph(str(idx), st['cell']),
                Paragraph(xml_escape(ach.student.name), st['cell']),
                Paragraph(xml_escape(ach.student.roll_no), st['cell']),
                Paragraph(f"{xml_escape(ach.title)} ({xml_escape(ach.organization)})", st['cell']),
                Paragraph(xml_escape(ach.rule.category), st['cell']),
                Paragraph(ach.achievement_date.strftime('%d-%m-%Y'), st['cell']),
                Paragraph(xml_escape(ach.get_status_display()), st['cell']),
            ])

        records_table = Table(
            table_data,
            colWidths=[16 * mm, 48 * mm, 33 * mm, 88 * mm, 34 * mm, 26 * mm, 22 * mm],
            repeatRows=1,
        )
        records_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e3a8a')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#cbd5e1')),
            ('INNERGRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#e2e8f0')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ]))
        elements.append(records_table)
    else:
        elements.append(Paragraph("No achievement records matched the selected filters.", st['meta']))

    doc.build(elements, canvasmaker=_NumberedCanvas)
    buffer.seek(0)
    filename = f"VidyaSetu_Achievement_Report_{timezone.localdate().strftime('%Y%m%d')}.pdf"
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def generate_count_report_pdf(count_rows, count_filters, department_name):
    """Build and return a formatted PDF response for Achievement Count-Based Student Filtering."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=14 * mm,
        bottomMargin=18 * mm,
        title="Vidya Setu Student Achievement Count Report",
    )
    st = _build_pdf_styles()
    elements = []

    generated_date = timezone.localtime(timezone.now()).strftime('%d %b %Y, %I:%M %p')
    date_range_label = _format_date_range(count_filters.get('count_from_date'), count_filters.get('count_to_date'))
    category_label = 'All Categories' if count_filters.get('count_category') == 'ALL' else count_filters.get('count_category')
    safe_dept = xml_escape(department_name)
    safe_category = xml_escape(category_label)
    safe_date_range = xml_escape(date_range_label)

    elements.append(Paragraph("Vidya Setu — Digital Merit Wallet", st['title']))
    elements.append(Paragraph(f"{safe_dept} &nbsp;|&nbsp; Student Achievement Count Report", st['subtitle']))

    meta_rows = [
        [
            Paragraph("<b>Institution:</b> Vidya Setu Institution", st['meta']),
            Paragraph(f"<b>Department:</b> {safe_dept}", st['meta']),
        ],
        [
            Paragraph(f"<b>Category:</b> {safe_category}", st['meta']),
            Paragraph(f"<b>Minimum Count:</b> &ge; {count_filters.get('min_count_val', 1)}", st['meta']),
        ],
        [
            Paragraph(f"<b>Date Range:</b> {safe_date_range}", st['meta']),
            Paragraph(f"<b>Report Generated:</b> {xml_escape(generated_date)}", st['meta']),
        ],
    ]
    meta_table = Table(meta_rows, colWidths=[90 * mm, 90 * mm])
    meta_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
        ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#cbd5e1')),
        ('INNERGRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#e2e8f0')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
    ]))
    elements.append(meta_table)
    elements.append(Spacer(1, 6 * mm))

    elements.append(Paragraph(f"Matching Students ({len(count_rows)})", st['section']))
    if count_rows:
        table_data = [[
            Paragraph("Sl. No.", st['cell_bold']),
            Paragraph("Student Name", st['cell_bold']),
            Paragraph("USN", st['cell_bold']),
            Paragraph("Category", st['cell_bold']),
            Paragraph("Total Achievements", st['cell_bold']),
        ]]
        for idx, student in enumerate(count_rows, start=1):
            table_data.append([
                Paragraph(str(idx), st['cell']),
                Paragraph(xml_escape(student.name), st['cell']),
                Paragraph(xml_escape(student.roll_no), st['cell']),
                Paragraph(safe_category, st['cell']),
                Paragraph(str(student.filtered_ach_count), st['cell']),
            ])

        table = Table(table_data, colWidths=[18 * mm, 56 * mm, 36 * mm, 40 * mm, 30 * mm], repeatRows=1)
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e3a8a')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#cbd5e1')),
            ('INNERGRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#e2e8f0')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ]))
        elements.append(table)
    else:
        elements.append(Paragraph("No students matched the selected achievement count criteria.", st['meta']))

    doc.build(elements, canvasmaker=_NumberedCanvas)
    buffer.seek(0)
    filename = f"VidyaSetu_Achievement_Count_Report_{timezone.localdate().strftime('%Y%m%d')}.pdf"
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
