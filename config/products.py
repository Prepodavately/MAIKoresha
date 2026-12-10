PRODUCTS = (
    {"namespace": "", "name": "MAIKoresha", "home": "home", "logo": "koresha-logo.webp"},
    {"namespace": "projects", "name": "MAIProjects", "home": "projects:index", "logo": "projects-logo.webp"},
)


def product_switcher(request):
    namespace = getattr(request.resolver_match, "namespace", "")
    active = next((product for product in PRODUCTS if product["namespace"] == namespace), PRODUCTS[0])
    return {"products": PRODUCTS, "active_product": active}
