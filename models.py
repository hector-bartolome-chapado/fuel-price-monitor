"""
Database models for the Fuel Price Monitor.
Defines all tables: suppliers, prices, tank levels, and orders.
"""
from datetime import datetime, date
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


class Supplier(db.Model):
    """Oil company / petroleum supplier."""
    __tablename__ = "suppliers"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    email_identifier = db.Column(db.String(200), nullable=True,
                                  comment="Email address or keyword to identify this supplier")
    color = db.Column(db.String(7), default="#6366f1",
                      comment="Hex color for charts")
    is_active = db.Column(db.Boolean, default=True)
    notes = db.Column(db.Text, nullable=True)
    payment_terms = db.Column(db.String(200), nullable=True,
                               comment="e.g. Contado, 10 dÃ­as, 20 dÃ­as")
    order_deadline = db.Column(db.String(10), nullable=True,
                                comment="e.g. 15:00")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    prices = db.relationship("PriceEntry", backref="supplier", lazy="dynamic")

    def __repr__(self):
        return f"<Supplier {self.name}>"


class PriceEntry(db.Model):
    """Daily price from a supplier for a specific fuel product."""
    __tablename__ = "price_entries"

    id = db.Column(db.Integer, primary_key=True)
    supplier_id = db.Column(db.Integer, db.ForeignKey("suppliers.id"), nullable=False)
    date = db.Column(db.Date, nullable=False, default=date.today)
    product = db.Column(db.String(10), nullable=False,
                        comment="GOA, GOB, SP95")

    # Prices in â‚¬/mÂ³ as received
    base_price = db.Column(db.Float, nullable=False,
                           comment="Price in â‚¬/mÂ³ without IVA, as received")

    # Calculated fields (stored for quick queries)
    price_per_liter = db.Column(db.Float, nullable=True,
                                 comment="base_price / 1000")
    price_with_transport = db.Column(db.Float, nullable=True,
                                      comment="price_per_liter + transport cost, both before IVA")
    iva = db.Column(db.Float, default=0.10, comment="Fuel IVA rate (e.g. 0.10 = 10%)")
    final_price = db.Column(db.Float, nullable=True,
                            comment="(fuel net * (1 + fuel iva)) + (transport net * (1 + transport iva))")

    # Metadata
    source_email_subject = db.Column(db.String(500), nullable=True)
    raw_extracted_text = db.Column(db.Text, nullable=True)
    is_manual = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint("supplier_id", "date", "product",
                            name="uq_supplier_date_product"),
    )

    def calculate_prices(self, transport_cost_per_liter=0.01248, fuel_iva_rate=None, transport_iva_rate=None):
        """Calculate derived price fields from base_price with split IVA for fuel and transport."""
        fuel_iva = fuel_iva_rate if fuel_iva_rate is not None else (self.iva if self.iva is not None else 0.10)
        transport_iva = transport_iva_rate if transport_iva_rate is not None else 0.21
        self.iva = fuel_iva
        self.price_per_liter = self.base_price / 1000.0
        self.price_with_transport = self.price_per_liter + transport_cost_per_liter
        fuel_total = self.price_per_liter * (1 + fuel_iva)
        transport_total = transport_cost_per_liter * (1 + transport_iva)
        self.final_price = round(fuel_total + transport_total, 5)

    def __repr__(self):
        return f"<PriceEntry {self.product} {self.date} {self.base_price}â‚¬/mÂ³>"


class TankLevel(db.Model):
    """Manual tank level reading."""
    __tablename__ = "tank_levels"

    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False, default=date.today)
    product = db.Column(db.String(10), nullable=False, comment="GOA, GOB, SP95")
    tank_number = db.Column(db.Integer, default=1,
                            comment="Tank number (GB has 2 tanks)")
    level_liters = db.Column(db.Integer, nullable=False)
    level_mm = db.Column(db.Integer, nullable=True,
                          comment="Original measurement in mm, if available")
    water_level = db.Column(db.Float, nullable=True,
                            comment="Water level in mm from automatic probe")
    water_volume = db.Column(db.Float, nullable=True,
                             comment="Water volume from automatic probe")
    fuel_temperature = db.Column(db.Float, nullable=True,
                                 comment="Fuel temperature in Celsius")
    measured_at = db.Column(db.DateTime, nullable=True,
                            comment="Timestamp reported by the measuring system")
    source = db.Column(db.String(50), nullable=True,
                       comment="Origin of the tank reading, e.g. manual or VEEDER_ROOT")
    station_name = db.Column(db.String(120), nullable=True,
                             comment="Station or site name reported in the structured message")
    raw_payload = db.Column(db.Text, nullable=True,
                            comment="Raw structured payload used to generate the reading")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<TankLevel {self.product} T{self.tank_number} {self.level_liters}L>"


class Order(db.Model):
    """Purchase order record."""
    __tablename__ = "orders"

    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False, default=date.today)
    supplier_id = db.Column(db.Integer, db.ForeignKey("suppliers.id"), nullable=False)
    product = db.Column(db.String(10), nullable=False)
    quantity_liters = db.Column(db.Integer, nullable=False,
                                comment="Ordered quantity in liters")
    price_per_m3 = db.Column(db.Float, nullable=True,
                              comment="Agreed price in â‚¬/mÂ³")
    total_cost = db.Column(db.Float, nullable=True)
    status = db.Column(db.String(20), default="pending",
                       comment="pending, confirmed, delivered, cancelled")
    delivery_date = db.Column(db.Date, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    supplier = db.relationship("Supplier", backref="orders")

    def __repr__(self):
        return f"<Order {self.product} {self.quantity_liters}L from {self.supplier_id}>"


class EmailCheckRun(db.Model):
    """Execution record for each email refresh run (manual or scheduler)."""
    __tablename__ = "email_check_runs"

    id = db.Column(db.Integer, primary_key=True)
    trigger_source = db.Column(db.String(20), nullable=False, default="SCHEDULER")
    started_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    finished_at = db.Column(db.DateTime, nullable=True)
    found_emails = db.Column(db.Integer, default=0)
    processed_emails = db.Column(db.Integer, default=0)
    skipped_emails = db.Column(db.Integer, default=0)
    error = db.Column(db.Text, nullable=True)

    def __repr__(self):
        return f"<EmailCheckRun {self.trigger_source} {self.started_at}>"


class EmailLog(db.Model):
    """Log of processed emails to avoid duplicates."""
    __tablename__ = "email_logs"

    id = db.Column(db.Integer, primary_key=True)
    message_id = db.Column(db.String(500), unique=True, nullable=False)
    subject = db.Column(db.String(500), nullable=True)
    sender = db.Column(db.String(200), nullable=True)
    date_received = db.Column(db.DateTime, nullable=True)
    processed = db.Column(db.Boolean, default=False)
    prices_extracted = db.Column(db.Integer, default=0)
    error = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<EmailLog {self.subject}>"


class DeliveryImportRun(db.Model):
    """Execution log for importing delivery orders from Proconsi."""
    __tablename__ = "delivery_import_runs"

    id = db.Column(db.Integer, primary_key=True)
    started_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    finished_at = db.Column(db.DateTime, nullable=True)
    source_path = db.Column(db.String(500), nullable=True)
    snapshot_path = db.Column(db.String(500), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="running")
    rows_read = db.Column(db.Integer, default=0)
    rows_imported = db.Column(db.Integer, default=0)
    rows_updated = db.Column(db.Integer, default=0)
    error_message = db.Column(db.Text, nullable=True)


class DeliveryCustomer(db.Model):
    """Customer for delivery routing."""
    __tablename__ = "delivery_customers"

    id = db.Column(db.Integer, primary_key=True)
    external_customer_code = db.Column(db.String(120), unique=True, nullable=True)
    name = db.Column(db.String(200), nullable=False)
    phone = db.Column(db.String(80), nullable=True)
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    locations = db.relationship("DeliveryLocation", backref="customer", lazy="dynamic")
    orders = db.relationship("DeliveryOrder", backref="customer", lazy="dynamic")


class DeliveryLocation(db.Model):
    """Normalized delivery location with geocoding and validation state."""
    __tablename__ = "delivery_locations"

    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("delivery_customers.id"), nullable=False)
    address_line = db.Column(db.String(255), nullable=True)
    postal_code = db.Column(db.String(20), nullable=True)
    city = db.Column(db.String(120), nullable=True)
    province = db.Column(db.String(120), nullable=True)
    lat = db.Column(db.Float, nullable=True)
    lon = db.Column(db.Float, nullable=True)
    manual_lat = db.Column(db.Float, nullable=True)
    manual_lon = db.Column(db.Float, nullable=True)
    manual_label = db.Column(db.String(500), nullable=True)
    resolved_address_key = db.Column(db.String(500), nullable=True)
    geocode_status = db.Column(db.String(20), nullable=False, default="failed")
    geocode_source = db.Column(db.String(20), nullable=True)
    geocode_confidence = db.Column(db.Float, nullable=True)
    raw_address = db.Column(db.String(500), nullable=True)
    matched_address = db.Column(db.String(500), nullable=True)
    validation_state = db.Column(db.String(30), nullable=False, default="pending_validation")
    validation_notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    orders = db.relationship("DeliveryOrder", backref="location", lazy="dynamic")

    __table_args__ = (
        db.UniqueConstraint(
            "customer_id",
            "address_line",
            "postal_code",
            "city",
            name="uq_delivery_customer_address",
        ),
    )


class DeliveryOrder(db.Model):
    """Order to be delivered to end customers."""
    __tablename__ = "delivery_orders"

    id = db.Column(db.Integer, primary_key=True)
    external_order_id = db.Column(db.String(120), nullable=True)
    external_line_id = db.Column(db.String(120), nullable=True, default="1")
    import_run_id = db.Column(db.Integer, db.ForeignKey("delivery_import_runs.id"), nullable=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("delivery_customers.id"), nullable=False)
    location_id = db.Column(db.Integer, db.ForeignKey("delivery_locations.id"), nullable=False)
    source_type = db.Column(db.String(20), nullable=False, default="imported")
    source_status = db.Column(db.String(120), nullable=True)
    delivery_date = db.Column(db.Date, nullable=True)
    order_date = db.Column(db.Date, nullable=True)
    product_code = db.Column(db.String(20), nullable=False)
    quantity_liters = db.Column(db.Integer, nullable=False, default=0)
    is_pending = db.Column(db.Boolean, default=True)
    candidate_for_routing = db.Column(db.Boolean, default=True)
    review_state = db.Column(db.String(20), default="pending_review")
    review_reason = db.Column(db.String(120), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    reviewed_by = db.Column(db.String(120), nullable=True)
    is_manual = db.Column(db.Boolean, default=False)
    manual_input_address = db.Column(db.String(500), nullable=True)
    notes = db.Column(db.Text, nullable=True)
    raw_payload_json = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    route_stops = db.relationship("DeliveryRouteStop", backref="order", lazy="dynamic")

    __table_args__ = (
        db.UniqueConstraint(
            "external_order_id",
            "external_line_id",
            name="uq_delivery_external_order_line",
        ),
    )


class DeliveryGasCenter(db.Model):
    """Refuel centers used when a route needs replenishment."""
    __tablename__ = "delivery_gas_centers"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(30), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    lat = db.Column(db.Float, nullable=False)
    lon = db.Column(db.Float, nullable=False)
    address = db.Column(db.String(255), nullable=True)
    is_active = db.Column(db.Boolean, default=True)

    route_stops = db.relationship("DeliveryRouteStop", backref="gas_center", lazy="dynamic")


class DeliveryVehicle(db.Model):
    """Vehicle used for delivery routes, optionally with multiple product compartments."""
    __tablename__ = "delivery_vehicles"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, unique=True)
    product_code = db.Column(db.String(20), nullable=False)
    capacity_liters = db.Column(db.Integer, nullable=False)
    goa_capacity_liters = db.Column(db.Integer, nullable=True)
    gob_capacity_liters = db.Column(db.Integer, nullable=True)
    sp95_capacity_liters = db.Column(db.Integer, nullable=True)
    start_lat = db.Column(db.Float, nullable=False)
    start_lon = db.Column(db.Float, nullable=False)
    start_name = db.Column(db.String(120), nullable=False)
    active = db.Column(db.Boolean, default=True)

    route_plans = db.relationship("DeliveryRoutePlan", backref="vehicle", lazy="dynamic")

    def capacity_by_product(self):
        capacities = {
            "GOA": int(self.goa_capacity_liters or 0),
            "GOB": int(self.gob_capacity_liters or 0),
            "SP95": int(self.sp95_capacity_liters or 0),
        }
        if any(value > 0 for value in capacities.values()):
            return {code: value for code, value in capacities.items() if value > 0}
        return {self.product_code: int(self.capacity_liters or 0)}

    def supported_product_codes(self):
        return list(self.capacity_by_product().keys())

    def is_multi_product_vehicle(self):
        return len(self.capacity_by_product()) > 1

    def capacity_summary(self):
        parts = [f"{code} {liters}L" for code, liters in self.capacity_by_product().items()]
        return " Â· ".join(parts)


class DeliveryRoutePlan(db.Model):
    """Header row for a calculated delivery route."""
    __tablename__ = "delivery_route_plans"

    id = db.Column(db.Integer, primary_key=True)
    route_date = db.Column(db.Date, nullable=False, default=date.today)
    product_code = db.Column(db.String(20), nullable=False)
    vehicle_id = db.Column(db.Integer, db.ForeignKey("delivery_vehicles.id"), nullable=False)
    status = db.Column(db.String(20), default="draft")
    started_from_base = db.Column(db.Boolean, default=True)
    returns_to_base = db.Column(db.Boolean, default=True)
    total_km = db.Column(db.Float, default=0.0)
    total_stops = db.Column(db.Integer, default=0)
    total_deliveries = db.Column(db.Integer, default=0)
    total_refuels = db.Column(db.Integer, default=0)
    algorithm_version = db.Column(db.String(80), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    route_stops = db.relationship(
        "DeliveryRouteStop",
        backref="route_plan",
        lazy="dynamic",
        cascade="all, delete-orphan",
        order_by="DeliveryRouteStop.stop_order.asc()",
    )
    messages = db.relationship(
        "DeliveryRouteMessage",
        backref="route_plan",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )


class DeliveryRouteStop(db.Model):
    """Stop sequence for a delivery route."""
    __tablename__ = "delivery_route_stops"

    id = db.Column(db.Integer, primary_key=True)
    route_plan_id = db.Column(db.Integer, db.ForeignKey("delivery_route_plans.id"), nullable=False)
    stop_order = db.Column(db.Integer, nullable=False)
    stop_type = db.Column(db.String(20), nullable=False)
    product_code = db.Column(db.String(20), nullable=True)
    order_id = db.Column(db.Integer, db.ForeignKey("delivery_orders.id"), nullable=True)
    gas_center_id = db.Column(db.Integer, db.ForeignKey("delivery_gas_centers.id"), nullable=True)
    label = db.Column(db.String(255), nullable=False)
    lat = db.Column(db.Float, nullable=False)
    lon = db.Column(db.Float, nullable=False)
    demand_liters = db.Column(db.Integer, default=0)
    remaining_capacity_before = db.Column(db.Integer, nullable=True)
    remaining_capacity_after = db.Column(db.Integer, nullable=True)
    remaining_detail_before = db.Column(db.Text, nullable=True)
    remaining_detail_after = db.Column(db.Text, nullable=True)
    distance_from_prev_km = db.Column(db.Float, nullable=True)
    cumulative_km = db.Column(db.Float, nullable=True)
    google_maps_segment_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class DeliveryRouteMessage(db.Model):
    """Messages sent to the driver for a route."""
    __tablename__ = "delivery_route_messages"

    id = db.Column(db.Integer, primary_key=True)
    route_plan_id = db.Column(db.Integer, db.ForeignKey("delivery_route_plans.id"), nullable=False)
    channel = db.Column(db.String(20), nullable=False, default="whatsapp")
    recipient = db.Column(db.String(120), nullable=True)
    message_body = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), default="queued")
    sent_at = db.Column(db.DateTime, nullable=True)
    error_message = db.Column(db.Text, nullable=True)
