# custom_make_for_shortfall/models/stock_move.py
from odoo import models, fields, api
from odoo.tools import float_compare, float_round
import logging

_logger = logging.getLogger(__name__)

class StockMove(models.Model):
    _inherit = 'stock.move'

    # Field Char agar teks dinamis (bisa menangkap nama SPB)
    custom_detail_status = fields.Char(string="Action Status", compute="_compute_custom_detail_status", store=False)

    @api.depends('state', 'product_uom_qty', 'reserved_availability', 'product_id', 'raw_material_production_id')
    def _compute_custom_detail_status(self):
        for move in self:
            if not move.raw_material_production_id or move.state in ('done', 'cancel') or move.product_id.type != 'product':
                move.custom_detail_status = False
                continue

            rounding = move.product_uom.rounding
            butuh = float_round(move.product_uom_qty, precision_rounding=rounding)
            dapat = float_round(move.reserved_availability, precision_rounding=rounding)
            kurang = float_round(butuh - dapat, precision_rounding=rounding)

            # LEVEL 1: READY
            if float_compare(kurang, 0.0, precision_rounding=rounding) <= 0:
                move.custom_detail_status = '🟢 Ready to Consume'
                continue

            mo = move.raw_material_production_id
            warehouse = mo.picking_type_id.warehouse_id
            main_loc = warehouse.lot_stock_id
            pre_prod_loc = mo.location_src_id

            # --- CEK MEJA PRODUKSI ---
            quants_meja = self.env['stock.quant'].search([
                ('product_id', '=', move.product_id.id),
                ('location_id', 'child_of', pre_prod_loc.id)
            ])
            free_di_meja = sum(q.quantity - q.reserved_quantity for q in quants_meja)
            free_di_meja_bersih = float_round(free_di_meja, precision_rounding=rounding)

            # LEVEL 2: TO ASSIGN
            if float_compare(free_di_meja_bersih, kurang, precision_rounding=rounding) >= 0:
                move.custom_detail_status = '🟡 Available (Need Assign)'
                continue
            
            kurang_real = float_round(kurang - free_di_meja_bersih, precision_rounding=rounding)

            # --- AMBIL DATA GUDANG PUSAT ---
            quants_main = self.env['stock.quant'].search([
                ('product_id', '=', move.product_id.id),
                ('location_id', 'child_of', main_loc.id)
            ])
            free_di_pusat = sum(q.quantity - q.reserved_quantity for q in quants_main)
            free_di_pusat_bersih = float_round(free_di_pusat, precision_rounding=rounding)

            # --- AMBIL DATA PR / PO ---
            prod_ctx = move.product_id.with_context(location=main_loc.id)
            forecast = float_round(prod_ctx.virtual_available, precision_rounding=rounding)
            
            existing_pr = self.env['purchase.request'].search([
                ('origin', '=', mo.name),
                ('state', 'not in', ('rejected', 'done'))
            ], limit=1)
            is_in_pr = any(line.product_id.id == move.product_id.id for line in existing_pr.line_ids) if existing_pr else False

            # --- RADAR OTW PRESISI TINGGI ---
            active_moves_otw = self.env['stock.move'].search([
                ('picking_id.origin', '=', mo.name),
                ('picking_id.location_dest_id', '=', pre_prod_loc.id),
                ('picking_id.state', 'not in', ('done', 'cancel')),
                ('state', 'not in', ('done', 'cancel', 'draft')), 
                ('product_id', '=', move.product_id.id)
            ])
            on_the_way = sum(m.product_uom_qty for m in active_moves_otw)
            on_the_way_bersih = float_round(on_the_way, precision_rounding=rounding)

            # Siapkan string SPB
            spb_names = list(set(active_moves_otw.mapped('picking_id.name')))
            str_spb = ", ".join(spb_names) if spb_names else ""
            
            # =========================================================
            # LOGIKA BARU: MENGAKOMODASI PUSH DEMAND
            # =========================================================
            if float_compare(on_the_way_bersih, kurang_real, precision_rounding=rounding) >= 0:
                # SPB sudah terbit untuk menutupi seluruh kekurangan di meja
                if float_compare(free_di_pusat_bersih, kurang_real, precision_rounding=rounding) >= 0:
                    # Fisik gudang CUKUP untuk dikirim langsung
                    move.custom_detail_status = f'🟣 On the Way ({str_spb})'
                else:
                    # Fisik gudang KURANG, jadi SPB ini akan "Waiting" sampai PR datang
                    if forecast > 0 or is_in_pr:
                        move.custom_detail_status = f'🔵 Waiting PR/Incoming ({str_spb})'
                    else:
                        move.custom_detail_status = f'🔴 Out of Stock! ({str_spb})'
            else:
                # SPB belum dibuat atau kuantitasnya kurang (misal user belum klik assign/confirm)
                if float_compare(free_di_pusat_bersih, 0.0, precision_rounding=rounding) > 0:
                    move.custom_detail_status = '🟠 Need SPB'
                elif forecast > 0 or is_in_pr:
                    move.custom_detail_status = '🔵 Waiting PR/Incoming'
                else:
                    move.custom_detail_status = '🔴 Out of Stock!'