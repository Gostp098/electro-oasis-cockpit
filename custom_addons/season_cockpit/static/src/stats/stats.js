/** @odoo-module **/

import { Component, onWillStart, onWillUnmount, useEffect, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { loadBundle } from "@web/core/assets";
import { getColor } from "@web/core/colors/colors";

export class SeasonCockpitStats extends Component {
    static template = "season_cockpit.Stats";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({
            data: null, busy: false,
            period: "12m", date_from: "", date_to: "", categ_id: 0, rank_by: "margin",
        });
        this.canvas = useRef("trend");
        this.chart = null;
        onWillStart(async () => {
            await loadBundle("web.chartjs_lib");      // the chart library of Odoo's own Graph view
            await this.load();
        });
        useEffect(() => this.drawChart(), () => [this.state.data]);
        onWillUnmount(() => this.chart && this.chart.destroy());
    }

    async load() {
        this.state.busy = true;
        try {
            const s = this.state;
            this.state.data = await this.orm.call("season.cockpit.stats", "get_data", [], {
                period: s.period, date_from: s.date_from || null, date_to: s.date_to || null,
                categ_id: Number(s.categ_id) || false, rank_by: s.rank_by,
            });
            if (s.period !== "custom") {
                s.date_from = this.state.data.start;
                s.date_to = this.state.data.end;
            }
        } finally {
            this.state.busy = false;
        }
    }

    setFilter(name, value) {
        this.state[name] = value;
        this.load();
    }

    drawChart() {
        const d = this.state.data;
        if (!this.canvas.el || !d || !window.Chart) {
            return;
        }
        if (this.chart) {
            this.chart.destroy();
        }
        this.chart = new window.Chart(this.canvas.el, {
            type: "bar",
            data: {
                labels: d.trend.labels,
                datasets: d.trend.series.map((s, i) => ({
                    label: s.name, data: s.data, backgroundColor: getColor(i), stack: "sales",
                })),
            },
            options: {
                maintainAspectRatio: false,
                animation: false,
                scales: { x: { stacked: true }, y: { stacked: true, beginAtZero: true } },
                plugins: { legend: { position: "bottom" } },
            },
        });
    }

    openRecords(target) {
        if (!target) {
            return;
        }
        if (target.action) {
            this.action.doAction(target.action);
            return;
        }
        this.action.doAction({
            type: "ir.actions.act_window",
            name: target.name,
            res_model: target.model,
            domain: target.domain,
            views: [[false, "list"], [false, "form"]],
            target: "current",
        });
    }

    open(model, id) {
        this.action.doAction({
            type: "ir.actions.act_window", res_model: model, res_id: id,
            views: [[false, "form"]], target: "current",
        });
    }

    async order(productId) {
        const action = await this.orm.call("season.cockpit.stats", "action_order_product", [productId]);
        await this.action.doAction(action, { onClose: () => this.load() });
    }

    async discount(alertId) {
        const action = await this.orm.call("season.cockpit.alert", "action_discount", [[alertId]]);
        if (action) {
            await this.action.doAction(action, { onClose: () => this.load() });
        }
    }
}

registry.category("actions").add("season_cockpit.stats", SeasonCockpitStats);
