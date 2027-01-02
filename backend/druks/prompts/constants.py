from jinja2 import TemplateError

# Jinja lets Python report an invalid operation on the values of an expression.
TEMPLATE_ERRORS = (TemplateError, TypeError, ValueError, ArithmeticError, LookupError)
