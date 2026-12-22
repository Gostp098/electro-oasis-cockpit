/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

export class SeasonCockpitDashboard extends Component {
    static template = "season_cockpit.Dashboard";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({ data: null, busy: false });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.data = await this.orm.call("season.cockpit.dashboard", "get_data", []);
    }

    open(model, id) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: id,
            views: [[false, "form"]],
            target: "current",
        });
    }

    async review(ev, alertId, method) {
        ev.stopPropagation();
        await this.orm.call("season.cockpit.alert", method, [[alertId]]);
        await this.load();
    }

    async draftPo(ev, alertId) {
        ev.stopPropagation();
        const action = await this.orm.call("season.cockpit.alert", "action_draft_po", [[alertId]]);
        if (action) {
            await this.action.doAction(action, { onClose: () => this.load() });
        }
    }

    async recalculate() {
        this.state.busy = true;
        try {
            await this.action.doAction("season_cockpit.action_recalculate");
            await this.load();
        } finally {
            this.state.busy = false;
        }
    }

    openList(xmlid) {
        this.action.doAction(xmlid);
    }
}

registry.category("actions").add("season_cockpit.dashboard", SeasonCockpitDashboard);
