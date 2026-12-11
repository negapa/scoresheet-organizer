"""Shared orchestration around the PDF renderer and selected format detector."""

from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
from uuid import uuid4

import cv2
import pymupdf

from .detection import DetectionConfig, DetectionResult, detect_scoresheets, save_debug
from .pdf_io import render_pdf
from .fullness import measure_rows, review_prompts
from .page_review import placeholder
from .rcf_detection import RCFProfile, detect_rcf, save_rcf_debug
from .rcf_fullness import measure_rcf_rows, RCFFullnessConfig
from .presets import get_preset, preset_for_format


def run_detection(pdfs, output_folder, *, category_links=None, notify=lambda event: None,
                  cancelled=lambda: False, dpi=150, analyze_fullness=False, wait_if_paused=lambda: None,
                  form_format='notch'):
    """Process each source in selection order and every page in physical order.

    Cancellation occurs between pages. A checkpoint always identifies partial
    runs; sequence numbers describe sheets, never assigned board numbers.
    """
    if not pdfs or any(not p.category or p.round is None or p.parse_issue for p in pdfs):
        raise ValueError("Add PDFs and resolve category/round metadata before detection.")
    if not str(output_folder).strip():
        raise ValueError("Choose an output folder.")
    config = DetectionConfig(form_format=form_format, padding_pct=10.0 if form_format == 'ascc' else 5.0)
    formats = {pdf.form_format for pdf in pdfs}
    if formats - {"notch", "rcf"}:
        raise ValueError("Choose a known format for every PDF before detection.")
    output = Path(output_folder).expanduser().resolve()
    run = output / ("detection_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8])
    run.mkdir(parents=True, exist_ok=False)
    report = {"schema_version": 1, "stage": 3 if analyze_fullness else 2, "status": "running", "dpi": dpi,
              "config": asdict(config), "form_format": form_format, "category_links": category_links or {},
              "profiles": sorted(formats), "fullness_analysis_pending": False,
              **({"rcf_fullness_config": asdict(RCFFullnessConfig())} if "rcf" in formats else {}),
              "inputs": [asdict(p) for p in pdfs], "pages": [], "sheets": [], "errors": [],
              "total_pages": 0, "completed_pages": 0, "review_pages": 0}

    def checkpoint():
        pending = run / "run.json.tmp"
        pending.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        pending.replace(run / "run.json")

    checkpoint()
    try:
        counts = []
        for pdf in pdfs:
            try:
                with pymupdf.open(pdf.path) as doc:
                    if not doc.is_pdf or doc.needs_pass or not len(doc):
                        raise ValueError("PDF is empty, locked, or invalid.")
                    counts.append(len(doc))
            except (OSError, ValueError, RuntimeError) as exc:
                counts.append(0)
                report["errors"].append({"source_pdf": pdf.path, "error": str(exc)})
        report["total_pages"] = sum(counts)
        notify({"kind": "started", "run": str(run), "total": report["total_pages"]})
        for source_index, (pdf, count) in enumerate(zip(pdfs, counts), 1):
            if cancelled():
                break
            if not count:
                continue
            source_sequence = 0
            profile = pdf.form_format
            preset = get_preset(pdf.preset_id) if pdf.preset_id else preset_for_format(profile)
            if pdf.preset_id and preset.legacy_format != profile:
                raise ValueError(f"{pdf.path}: preset {preset.id} does not match its format.")
            rcf_profile = RCFProfile.from_preset(preset) if profile == "rcf" else None
            try:
                # The generator is closed explicitly when cancellation stops iteration.
                pages = render_pdf(pdf.path, dpi=dpi)
                try:
                    for page in pages:
                        wait_if_paused()
                        if cancelled():
                            break
                        notify({"kind": "page", "source": pdf.path, "page": page.page_number,
                                "source_pages": count, "completed": report["completed_pages"],
                                "total": report["total_pages"]})
                        try:
                            result = detect_rcf(page.image, rcf_profile) if profile == "rcf" else detect_scoresheets(page.image, config)
                        except (ValueError, RuntimeError, cv2.error) as exc:
                            result = DetectionResult([], page.image[:, :, 0] * 0,
                                warnings=[f'Detection failed: {exc}. Original page reserved for review.'])
                        directory = run / f"pdf_{source_index:03d}" / f"page_{page.page_number:04d}"
                        if profile == "rcf":
                            save_rcf_debug(page.image, result, directory, pdf.path, page.page_number, rcf_profile, save_natural=True)
                        else:
                            save_debug(page.image, result, directory, source_pdf=pdf.path,
                                       page_number=page.page_number, config=config)
                        inventory_warnings = (["RCF candidate requires sheet inventory review."] if result.rejected else []) if profile == "rcf" else result.warnings
                        relative = directory.relative_to(run)
                        page_record = {"source_index": source_index, "source_pdf": pdf.path,
                                       "category": pdf.category, "round": pdf.round,
                                       "page_number": page.page_number,
                                       "metadata": (relative / "detections.json").as_posix(),
                                       "overlay": (relative / "overlay.png").as_posix(),
                                       "sheet_count": len(result.sheets), "warnings": inventory_warnings,
                                       "form_format": profile, "preset_id": preset.id,
                                       "format_warnings": result.warnings if profile == "rcf" else []}
                        report["pages"].append(page_record)
                        if not result.sheets:
                            source_sequence += 1
                            crop = relative / 'undetected_page.png'
                            cv2.imwrite(str(run / crop), cv2.cvtColor(page.image, cv2.COLOR_RGB2BGR))
                            report['sheets'].append(placeholder(page_record, crop.as_posix()) | {
                                'sequence': len(report['sheets']) + 1, 'source_sequence': source_sequence})
                        for sheet in result.sheets:
                            source_sequence += 1
                            fullness = {}
                            if analyze_fullness:
                                if profile == 'rcf':
                                    measurement = measure_rcf_rows(sheet.normalized, sheet.normalized_table, sheet.grid_start_fraction, header_verified=sheet.header_verified, grid_spec=preset.grid)
                                elif form_format == 'ascc':
                                    from .ascc_detection import measure_ascc_rows
                                    measurement = measure_ascc_rows(sheet)
                                else:
                                    measurement = measure_rows(sheet.normalized)
                                filename = f'sheet_{sheet.sheet_index:03d}_fullness.json'
                                (directory / filename).write_text(json.dumps(measurement, indent=2) + '\n', encoding='utf-8')
                                # Keep checkpoints small: detailed 60-row densities are
                                # written once beside each crop, not on every later page.
                                fullness = {key: value for key, value in measurement.items() if key != 'rows'}
                                fullness['measurements_file'] = (relative / filename).as_posix()
                            report["sheets"].append({"sequence": len(report["sheets"]) + 1,
                                "source_sequence": source_sequence, "source_index": source_index,
                                "source_pdf": pdf.path, "category": pdf.category, "round": pdf.round,
                                "page_number": page.page_number, "sheet_index": sheet.sheet_index,
                                "crop": (relative / f"sheet_{sheet.sheet_index:03d}.png").as_posix(),
                                "normalized": (relative / f"sheet_{sheet.sheet_index:03d}_normalized.png").as_posix(),
                                **({'board_bbox': sheet.board_bbox,
                                    'table_corners': sheet.table_corners.tolist(),
                                    'normalized_table': sheet.normalized_table.tolist(),
                                    'grid_start_fraction': sheet.grid_start_fraction,
                                    'board_crop': (relative / f'sheet_{sheet.sheet_index:03d}_board.png').as_posix()}
                                   if form_format == 'ascc' else {}),
                                **({'form_format': 'rcf', 'preset_id': preset.id, 'board_bbox': sheet.board_bbox,
                                    'table_corners': sheet.table_corners.tolist(),
                                    'normalized_table': sheet.normalized_table.tolist(),
                                    'normalized_paper': cv2.perspectiveTransform(sheet.paper_corners[None], sheet.transform)[0].tolist(),
                                    'grid_start_fraction': sheet.grid_start_fraction,
                                    'header_verified': sheet.header_verified,
                                    'review_reasons': [],
                                    'padding_clipped_by_source': sheet.padding_clipped_by_source,
                                    'board_crop': (relative / f'sheet_{sheet.sheet_index:03d}_board.png').as_posix()}
                                   if profile == 'rcf' else {}),
                                **({'fullness': fullness} if analyze_fullness else {})})
                        if result.sheets and inventory_warnings:
                            # Position/count are provisional until the dedicated page review.
                            source_sequence += 1
                            crop = relative / 'undetected_page.png'
                            cv2.imwrite(str(run / crop), cv2.cvtColor(page.image, cv2.COLOR_RGB2BGR))
                            report['sheets'].append(placeholder(page_record, crop.as_posix()) | {
                                'sequence': len(report['sheets']) + 1, 'source_sequence': source_sequence})
                        report["completed_pages"] += 1
                        report["review_pages"] += bool(inventory_warnings)
                        checkpoint()
                        notify({"kind": "saved", "completed": report["completed_pages"],
                                "total": report["total_pages"], "sheets": len(report["sheets"]),
                                "review_pages": report["review_pages"], **page_record})
                finally:
                    pages.close()
            except (OSError, ValueError, RuntimeError, cv2.error) as exc:
                report["errors"].append({"source_pdf": pdf.path, "error": str(exc)})
                checkpoint()
                notify({"kind": "error", "source": pdf.path, "error": str(exc)})
        report["status"] = ("cancelled" if cancelled() else "failed" if report["errors"]
                            else "needs_review" if report["review_pages"] else "complete")
        if analyze_fullness:
            report['detection_status'] = report['status']
            report['fullness_prompts'] = review_prompts(report)
            if any(sheet.get('review_reasons') for sheet in report['sheets']) and report['status'] == 'complete':
                report['status'] = 'needs_review'
            if report['status'] == 'complete' and report['fullness_prompts']:
                report['status'] = 'needs_review'
    except Exception as exc:
        report["status"] = "failed"
        report["errors"].append({"error": str(exc)})
        raise
    finally:
        checkpoint()
    return run, report


def detection_worker(pdfs, output_folder, links, events, stop):
    """Spawned process entry point; Tk and PDF processing never share a thread."""
    try:
        run, report = run_detection(pdfs, output_folder, category_links=links,
                                    notify=events.put, cancelled=stop.is_set, analyze_fullness=True)
        events.put({"kind": "finished", "run": str(run), "status": report["status"],
                    "completed": report["completed_pages"], "total": report["total_pages"],
                    "sheets": len(report["sheets"]), "review_pages": report["review_pages"],
                    "errors": report["errors"], "fullness_prompts": report.get('fullness_prompts', [])})
    except Exception as exc:
        events.put({"kind": "fatal", "error": str(exc)})
