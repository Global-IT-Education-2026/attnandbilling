"""
Background Task: Automatic Certificate Generation
Finds all students who have passed their final exam at least 24 hours ago,
performs a complete eligibility checklist validation, and issues their certificates.

Run as:
    python scripts/auto_generate_certificates.py
"""

import sys
import os
import datetime

# Add project root to sys.path to enable absolute imports
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from db import get_conn
from modules.certificates.services import EligibilityService, CertificateService
from modules.certificates.automatic import find_certificate_candidates
from services.tenant_context import get_current_institute_id


def run():
    print("-------------------------------------------------------------------")
    print(f"Starting Certificate Auto-Generation Task at: {datetime.datetime.now()}")
    print("-------------------------------------------------------------------")

    conn = get_conn()
    try:
        cur = conn.cursor()

        # 1. Fetch certificate settings
        settings = EligibilityService.get_settings(cur)
        if settings.get("auto_generate_certificates", 1) != 1:
            print("Automatic certificate generation is disabled in settings. Exiting.")
            return

        pass_threshold = settings.get("default_pass_percentage", 50.0)

        # 2. Share the portal's course/program resolution and 24-hour candidate gate.
        passed_attempts = find_certificate_candidates(
            cur, get_current_institute_id(default=1), pass_threshold
        )

        if not passed_attempts:
            print("No new eligible candidates found with final exams completed > 24 hours ago.")
            return

        print(f"Found {len(passed_attempts)} candidate(s) to evaluate.")
        success_count = 0

        for candidate in passed_attempts:
            student_id = candidate["student_id"]
            course_id = candidate["course_id"]
            student_name = candidate["student_name"]
            course_name = candidate["course_name"]

            print(f"\nEvaluating: {student_name} (ID: {student_id}) for '{course_name}'")

            # Verify complete eligibility
            is_eligible, reasons, details = EligibilityService.check_eligibility(cur, student_id, course_id)

            if not is_eligible:
                unmet = [k for k, v in reasons.items() if not v]
                print(f"  -> Candidate not eligible. Unmet conditions: {', '.join(unmet)}")
                continue

            score = details.get("exam_score", 0)
            completion_date = details.get("completion_date", "")
            print(f"  -> Eligible! Combined Score: {score}%, Completion Date: {completion_date}")

            # Attempt transactional issuance
            try:
                cert_no = CertificateService.issue_certificate(
                    conn,
                    student_id,
                    course_id,
                    performed_by=None,
                    ip_address="Background Cron",
                    user_agent="System Auto-Generation Flow",
                    force=False
                )
                conn.commit()
                print(f"  -> SUCCESS! Certificate generated: {cert_no}")
                success_count += 1
            except Exception as e:
                conn.rollback()
                print(f"  -> ERROR generating certificate: {str(e)}")

        print("\n-------------------------------------------------------------------")
        print(f"Process finished. Generated {success_count} new certificate(s).")
        print("-------------------------------------------------------------------")

    finally:
        conn.close()


if __name__ == "__main__":
    run()
