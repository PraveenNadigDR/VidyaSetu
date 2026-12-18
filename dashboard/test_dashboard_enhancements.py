from datetime import date
import shutil
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from dashboard.models import Achievement, Faculty, MeritRule, Student


TEMP_MEDIA = tempfile.mkdtemp()


@override_settings(
    MEDIA_ROOT=TEMP_MEDIA,
    STORAGES={
        'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
        'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    },
)
class DashboardEnhancementsTestCase(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA, ignore_errors=True)

    def setUp(self):
        self.client = Client()

        # Users: HOD, Faculty, Student 1, Student 2
        self.hod_user = User.objects.create_superuser('hod_test', 'hod@test.edu', 'pass1234')

        self.fac_user = User.objects.create_user('FAC001', 'fac@test.edu', 'pass1234')
        self.faculty = Faculty.objects.create(
            user=self.fac_user,
            faculty_id='FAC001',
            name='Dr. Kiran Sharma',
            department='ISE',
            email='fac@test.edu',
        )

        self.st1_user = User.objects.create_user('1BI22IS001', 'st1@test.edu', 'pass1234')
        self.student1 = Student.objects.create(
            user=self.st1_user,
            roll_no='1BI22IS001',
            name='Ananya Rao',
            department='ISE',
            semester=5,
            email='st1@test.edu',
        )

        self.st2_user = User.objects.create_user('1BI22IS002', 'st2@test.edu', 'pass1234')
        self.student2 = Student.objects.create(
            user=self.st2_user,
            roll_no='1BI22IS002',
            name='Rohan Verma',
            department='ISE',
            semester=5,
            email='st2@test.edu',
        )

        self.rule_hack = MeritRule.objects.create(category='Hackathon', points=100)
        self.rule_work = MeritRule.objects.create(category='Workshop', points=25)
        self.rule_intern = MeritRule.objects.create(category='Internship', points=150)

        cert_img = SimpleUploadedFile('cert.png', b'\x89PNG\r\n\x1a\n\x00\x00', content_type='image/png')
        cert_pdf = SimpleUploadedFile('cert.pdf', b'%PDF-1.4\n', content_type='application/pdf')

        # Achievements spanning different dates, categories, and statuses
        self.ach1 = Achievement.objects.create(
            student=self.student1,
            title='Smart India Hackathon & AI Challenge',
            rule=self.rule_hack,
            description='Built an AI-enabled platform.',
            achievement_date=date(2026, 12, 10),
            organization='Ministry of Education',
            certificate=cert_img,
            status='VERIFIED',
            points_awarded=100,
            verified_by=self.faculty,
            verified_at=timezone.now(),
            verification_note='Verified with certificate ID.',
        )
        self.ach2 = Achievement.objects.create(
            student=self.student1,
            title='Cloud Native Hackathon',
            rule=self.rule_hack,
            description='Built Kubernetes microservice.',
            achievement_date=date(2026, 12, 5),
            organization='CNCF',
            certificate=cert_img,
            status='PENDING',
        )
        self.ach3 = Achievement.objects.create(
            student=self.student1,
            title='Winter HackFest',
            rule=self.rule_hack,
            description='24-hour sprint.',
            achievement_date=date(2026, 12, 2),
            organization='IEEE',
            certificate=cert_pdf,
            status='VERIFIED',
            points_awarded=100,
            verified_by=self.faculty,
            verified_at=timezone.now(),
        )
        self.ach4 = Achievement.objects.create(
            student=self.student2,
            title='Django Backend Workshop',
            rule=self.rule_work,
            description='Completed 3-day hands-on workshop.',
            achievement_date=date(2026, 11, 15),
            organization='ACM Chapter',
            certificate=cert_img,
            status='VERIFIED',
            points_awarded=25,
            verified_by=self.faculty,
            verified_at=timezone.now(),
        )

    def test_sidebar_unchanged_and_sections_present_on_dashboards(self):
        self.client.force_login(self.fac_user)
        fac_res = self.client.get(reverse('faculty_dashboard'))
        self.assertEqual(fac_res.status_code, 200)
        self.assertContains(fac_res, 'Student Achievement History')
        self.assertContains(fac_res, 'Achievement Reports')
        # Ensure sidebar still does NOT contain Certificates or Reports menu items
        sidebar_html = fac_res.content.decode('utf-8').split('</aside>')[0]
        self.assertNotIn('Certificates', sidebar_html)
        self.assertNotIn('Reports', sidebar_html)

        self.client.force_login(self.hod_user)
        hod_res = self.client.get(reverse('hod_dashboard'))
        self.assertEqual(hod_res.status_code, 200)
        self.assertContains(hod_res, 'Department Achievement Analytics')
        self.assertContains(hod_res, 'Student Achievement History')
        self.assertContains(hod_res, 'Achievement Reports')
        hod_sidebar = hod_res.content.decode('utf-8').split('</aside>')[0]
        self.assertNotIn('Certificates', hod_sidebar)
        self.assertNotIn('Reports', hod_sidebar)

    def test_student_search_and_individual_history(self):
        self.client.force_login(self.fac_user)
        res = self.client.get(reverse('faculty_dashboard'), {'search_q': '1BI22IS001'})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context['history_total_count'], 3)
        history_html = res.content.decode('utf-8').split('id="student-history-section"')[1].split('id="achievement-reports-section"')[0]
        self.assertIn('Ananya Rao', history_html)
        self.assertNotIn('Django Backend Workshop', history_html)

        res_ind = self.client.get(reverse('faculty_dashboard'), {'student_id': self.student1.id})
        self.assertEqual(res_ind.status_code, 200)
        self.assertContains(res_ind, 'Individual Student Achievement History')
        self.assertContains(res_ind, 'Dr. Kiran Sharma')
        self.assertContains(res_ind, 'Smart India Hackathon &amp; AI Challenge')

    def test_date_category_and_count_filters(self):
        self.client.force_login(self.hod_user)
        res = self.client.get(reverse('hod_dashboard'), {
            'from_date': '2026-12-01',
            'to_date': '2026-12-18',
            'category': 'Hackathon',
        })
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context['report_summary']['total_achievements'], 3)
        self.assertEqual(res.context['report_summary']['total_unique_students'], 1)
        self.assertEqual(res.context['report_summary']['verified_count'], 2)
        self.assertEqual(res.context['report_summary']['pending_count'], 1)

        # Count-based filter: >= 3 Hackathons in Dec 2026 -> Ananya only
        res_cnt = self.client.get(reverse('hod_dashboard'), {
            'count_filter': '1',
            'count_category': 'Hackathon',
            'min_count': '3',
            'count_from_date': '2026-12-01',
            'count_to_date': '2026-12-31',
        })
        self.assertEqual(res_cnt.status_code, 200)
        self.assertEqual(len(res_cnt.context['count_results']), 1)
        self.assertEqual(res_cnt.context['count_results'][0].roll_no, '1BI22IS001')

    def test_achievement_detail_json_permissions_and_payload(self):
        # Student forbidden
        self.client.force_login(self.st1_user)
        st_res = self.client.get(reverse('achievement_detail_json', args=[self.ach1.id]))
        self.assertEqual(st_res.status_code, 403)

        # Faculty allowed & returns accurate verified_by_name
        self.client.force_login(self.fac_user)
        fac_res = self.client.get(reverse('achievement_detail_json', args=[self.ach1.id]))
        self.assertEqual(fac_res.status_code, 200)
        payload = fac_res.json()
        self.assertEqual(payload['title'], 'Smart India Hackathon & AI Challenge')
        self.assertEqual(payload['verified_by_name'], 'Dr. Kiran Sharma')
        self.assertEqual(payload['status'], 'VERIFIED')
        self.assertTrue(payload['is_image'])

        # Pending achievement shows empty verified_by_name
        pend_res = self.client.get(reverse('achievement_detail_json', args=[self.ach2.id]))
        self.assertEqual(pend_res.status_code, 200)
        self.assertEqual(pend_res.json()['verified_by_name'], '')
        self.assertEqual(pend_res.json()['status'], 'PENDING')

    def test_pdf_report_generation_faculty_and_hod(self):
        # Student must be redirected away from PDF endpoints
        self.client.force_login(self.st1_user)
        self.assertEqual(self.client.get(reverse('faculty_report_pdf')).status_code, 302)
        self.assertEqual(self.client.get(reverse('hod_report_pdf')).status_code, 302)

        # Faculty PDF endpoints (including ampersand in title for XML safety)
        self.client.force_login(self.fac_user)
        pdf1 = self.client.get(reverse('faculty_report_pdf'), {
            'from_date': '2026-12-01',
            'to_date': '2026-12-18',
            'category': 'Hackathon',
        })
        self.assertEqual(pdf1.status_code, 200)
        self.assertEqual(pdf1['Content-Type'], 'application/pdf')
        self.assertTrue(pdf1.content.startswith(b'%PDF-1.'))

        pdf2 = self.client.get(reverse('faculty_count_report_pdf'), {
            'count_category': 'Hackathon',
            'min_count': '2',
        })
        self.assertEqual(pdf2.status_code, 200)
        self.assertEqual(pdf2['Content-Type'], 'application/pdf')
        self.assertTrue(pdf2.content.startswith(b'%PDF-1.'))

        # HOD PDF endpoints
        self.client.force_login(self.hod_user)
        pdf3 = self.client.get(reverse('hod_report_pdf'))
        self.assertEqual(pdf3.status_code, 200)
        self.assertEqual(pdf3['Content-Type'], 'application/pdf')
        self.assertTrue(pdf3.content.startswith(b'%PDF-1.'))

        pdf4 = self.client.get(reverse('hod_count_report_pdf'), {
            'count_category': 'ALL',
            'min_count': '1',
        })
        self.assertEqual(pdf4.status_code, 200)
        self.assertEqual(pdf4['Content-Type'], 'application/pdf')
        self.assertTrue(pdf4.content.startswith(b'%PDF-1.'))
