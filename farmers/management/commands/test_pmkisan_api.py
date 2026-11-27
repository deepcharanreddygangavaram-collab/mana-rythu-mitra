"""
Django Management Command to safely test the PM-KISAN API from data.gov.in.

Fetches a small sample response, prints top-level keys, inspects a sample record,
and safeguards against exposing secret keys or modifying the database.
"""

import json
import os
from typing import Any, Dict
from django.core.management.base import BaseCommand
from farmers.services.pmkisan_service import fetch_pmkisan_data, PMKisanAPIError


class Command(BaseCommand):
    help = (
        "Safely tests the data.gov.in PM-KISAN API by fetching a small sample response. "
        "Prints top-level keys and structure without saving to the database."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--endpoint",
            type=str,
            default=None,
            help="Full resource URL on data.gov.in (defaults to DATA_GOV_IN_RESOURCE_URL env variable)",
        )
        parser.add_argument(
            "--api-key",
            type=str,
            default=None,
            help="API Key override (defaults to DATA_GOV_IN_API_KEY env variable)",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=2,
            help="Number of records to retrieve (default: 2)",
        )
        parser.add_argument(
            "--offset",
            type=int,
            default=0,
            help="Pagination offset (default: 0)",
        )
        parser.add_argument(
            "--state",
            type=str,
            default=None,
            help="Optional state filter (e.g. 'ANDHRA PRADESH')",
        )
        parser.add_argument(
            "--district",
            type=str,
            default=None,
            help="Optional district filter (e.g. 'GUNTUR')",
        )
        parser.add_argument(
            "--installment",
            type=int,
            default=None,
            help="Optional installment release number filter",
        )
        parser.add_argument(
            "--timeout",
            type=int,
            default=20,
            help="Request timeout in seconds (default: 20)",
        )
        parser.add_argument(
            "--save-sample",
            type=str,
            default=None,
            help="Optional file path to save the received JSON response for offline review",
        )

    def handle(self, *args, **options):
        endpoint = options.get("endpoint") or os.environ.get("DATA_GOV_IN_RESOURCE_URL")
        api_key = options.get("api-key") or os.environ.get("DATA_GOV_IN_API_KEY")
        limit = options.get("limit") or 2
        offset = options.get("offset") or 0
        state = options.get("state")
        district = options.get("district")
        installment = options.get("installment")
        timeout = options.get("timeout") or 20
        save_sample_path = options.get("save_sample")

        self.stdout.write("=" * 65)
        self.stdout.write(self.style.MIGRATE_HEADING("🌾 Rythu Mitra: PM-KISAN API Test Tool"))
        self.stdout.write("=" * 65)

        # Configuration Checks
        if not api_key:
            self.stdout.write(
                self.style.ERROR(
                    "❌ ERROR: API key is not configured.\n\n"
                    "Please set the environment variable:\n"
                    "  [System.Environment]::SetEnvironmentVariable('DATA_GOV_IN_API_KEY', 'your_key', 'Process')\n"
                    "Or provide it directly:\n"
                    "  python manage.py test_pmkisan_api --api-key YOUR_KEY"
                )
            )
            return

        if not endpoint:
            self.stdout.write(
                self.style.ERROR(
                    "❌ ERROR: Resource endpoint URL is not configured.\n\n"
                    "Please provide the resource URL from data.gov.in:\n"
                    "  python manage.py test_pmkisan_api --endpoint 'https://api.data.gov.in/resource/<resource_id>'\n"
                    "Or set the environment variable:\n"
                    "  [System.Environment]::SetEnvironmentVariable('DATA_GOV_IN_RESOURCE_URL', '<url>', 'Process')"
                )
            )
            return

        # Display masked configuration
        masked_key = (
            f"{api_key[:3]}...{api_key[-3:]}" if len(api_key) > 6 else "***"
        )
        self.stdout.write(f"Endpoint URL : {endpoint}")
        self.stdout.write(f"API Key      : {masked_key} (Protected)")
        self.stdout.write(f"Record Limit : {limit}")
        self.stdout.write(f"Offset       : {offset}")
        if state:
            self.stdout.write(f"Filter State : {state}")
        if district:
            self.stdout.write(f"Filter Dist  : {district}")
        if installment:
            self.stdout.write(f"Filter Inst# : {installment}")
        self.stdout.write("-" * 65)

        self.stdout.write("Connecting to data.gov.in API...")

        try:
            data = fetch_pmkisan_data(
                api_key=api_key,
                endpoint_url=endpoint,
                limit=limit,
                offset=offset,
                state=state,
                district=district,
                installment_no=installment,
                timeout=timeout,
            )
        except PMKisanAPIError as err:
            self.stdout.write(self.style.ERROR(f"\n❌ API Request Failed: {err}"))
            return
        except Exception as ex:
            self.stdout.write(self.style.ERROR(f"\n❌ Unexpected Error: {ex}"))
            return

        # Success Handling
        self.stdout.write(self.style.SUCCESS("✓ Response successfully received and parsed!\n"))

        # 1. Print Top-Level Keys
        top_keys = list(data.keys())
        self.stdout.write(self.style.MIGRATE_LABEL("📋 Top-level JSON Keys:"))
        self.stdout.write(f"   {top_keys}\n")

        # 2. Extract Common Metadata
        if "status" in data:
            self.stdout.write(f"• API Status: {data.get('status')}")
        if "total" in data:
            self.stdout.write(f"• Total Records in Dataset: {data.get('total')}")
        if "count" in data:
            self.stdout.write(f"• Returned Records in this batch: {data.get('count')}")
        if "title" in data:
            self.stdout.write(f"• Dataset Title: {data.get('title')}")

        # 3. Print Field Definitions if provided by data.gov.in
        fields = data.get("field") or data.get("fields")
        if isinstance(fields, list) and fields:
            self.stdout.write(self.style.MIGRATE_LABEL("\n📑 Schema Fields defined in dataset:"))
            for field in fields:
                if isinstance(field, dict):
                    f_name = field.get("id") or field.get("name") or "field"
                    f_type = field.get("type", "")
                    self.stdout.write(f"   - {f_name} ({f_type})")
                else:
                    self.stdout.write(f"   - {field}")

        # 4. Display At Most One Sample Record
        records = data.get("records")
        if isinstance(records, list) and len(records) > 0:
            sample_record = records[0]
            self.stdout.write(self.style.MIGRATE_LABEL("\n🔍 Sample Record (1 of " + str(len(records)) + "):"))
            self.stdout.write(json.dumps(sample_record, indent=4, ensure_ascii=False))
        elif isinstance(records, list) and len(records) == 0:
            self.stdout.write(self.style.WARNING("\n⚠️ No records found matching the specified query/filters."))
        else:
            self.stdout.write(self.style.WARNING("\n⚠️ 'records' key not found in response. Raw data snippet:"))
            # Print non-sensitive preview
            preview = {k: v for k, v in list(data.items())[:4]}
            self.stdout.write(json.dumps(preview, indent=4, ensure_ascii=False))

        # Optional Save to Disk
        if save_sample_path:
            try:
                with open(save_sample_path, "w", encoding="utf-8") as f_out:
                    json.dump(data, f_out, indent=4, ensure_ascii=False)
                self.stdout.write(self.style.SUCCESS(f"\n💾 Full sample JSON response saved to: {save_sample_path}"))
            except Exception as save_err:
                self.stdout.write(self.style.WARNING(f"\nCould not save sample file: {save_err}"))

        self.stdout.write("\n" + "=" * 65)
        self.stdout.write(self.style.SUCCESS("🛡️ Database Safety Guarantee: Zero database records were modified."))
        self.stdout.write("=" * 65)
